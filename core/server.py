"""The core server: two WebSocket endpoints over one session.

Owns the plumbing and nothing else. Recognition and hint generation are
injected, so the whole server can be exercised against the fake backends in
``core.stt.fake`` and ``core.llm.fake`` without model weights — which is the
only way it can be developed on a machine that cannot host a model.

One session at a time. The core serves one person on one call; a session
registry would be structure with no requirement behind it.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import hmac
import logging
import re
import shutil
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import websockets
from websockets.asyncio.server import Request, ServerConnection, serve
from websockets.datastructures import Headers
from websockets.http11 import Response

from core import protocol as p
from core.audio import DecodeError, LaneDecoder
from core.bleed import BleedGate
from core.devices import DeviceError, DeviceManager, LaneBusy
from core.factory import (
    ModelsError,
    assistant_config,
    build_assistant,
    build_generator,
    build_recognizer,
)
from core.llm.base import (
    AskContext,
    Assistant,
    HintContext,
    HintGenerator,
    SummaryRequest,
)
from core.models_config import ModelSettings, endpoints, locality
from core.session import vocabulary
from core.session.audio import HEADER_BYTES, AudioRecorder, stereo_range, stereo_size
from core.session.history import (
    ContextNote,
    Hint,
    HistoryError,
    HistoryStore,
    Line,
    Question,
    Recording,
    UserNote,
    now,
    render_markdown,
)
from core.session.memory import ConversationMemory, Job
from core.session.profiles import Profile, ProfileError, ProfileStore
from core.session.state import SessionPhase, SessionState, TransitionError
from core.stt.base import Recognizer, Segment
from core.vad import Detector, VadEvent

log = logging.getLogger("susurro.core")

DEFAULT_PORT = 8723

#: The console is static files with no build step, served from the same port as
#: the WebSocket endpoints so there is one address to remember and no CORS.
CONSOLE_ROOT = Path(__file__).resolve().parent.parent / "console"

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".json": "application/json",
}

#: Close codes. 1008 is "policy violation", which is what a bad token is.
CLOSE_UNAUTHORIZED = 1008
# A console refused for its token retries every second; say so once a minute.
REFUSAL_LOG_INTERVAL_S = 60.0
CLOSE_PROTOCOL = 1002

#: A hint that has not finished by now is abandoned. The user is in a
#: conversation: a suggestion that arrives after this is not late, it is noise,
#: and leaving the console saying "writing…" indefinitely is worse than saying
#: it failed. The fakes never hang, so nothing exercised this until a deadline
#: existed to test.
HINT_DEADLINE_S = 20.0

#: Time to first token beyond which the hint is abandoned. Much tighter than
#: the overall deadline: if the model has not started speaking by now it is
#: either stuck or so loaded that the answer would be useless anyway.
HINT_FIRST_TOKEN_DEADLINE_S = 8.0

#: A typed answer is read on purpose rather than in a glance, and it is longer,
#: so its deadlines are looser than a hint's. They still exist for the same
#: reason: a console saying "writing…" forever is worse than one saying it
#: failed. Not measured; generous guesses.
ASK_DEADLINE_S = 60.0
ASK_FIRST_TOKEN_DEADLINE_S = 15.0

#: A summary nobody is waiting for can take its time, up to a point: one that
#: has not finished in this long is abandoned and tried again later.
SUMMARY_DEADLINE_S = 60.0

#: After a failed summary, how long before trying again. A model server that is
#: down should not be asked again on every line spoken.
COMPACT_RETRY_S = 30.0

#: Earlier questions and answers a new question is given, so a follow-up has
#: something to follow.
ASK_EXCHANGES = 3

#: Microseconds in one audio frame; the unit of a lane's frame clock.
FRAME_US = p.FRAME_MS * 1000

#: Frames kept from before speech is declared, released when it starts. The
#: detector needs a couple of windows (~64 ms) to be sure and the first sound of
#: a sentence is already behind it by then; 15 frames is 300 ms of lead-in, which
#: is what keeps "so" from arriving as "o".
PREROLL_FRAMES = 15

#: Queued audio, in frames, past which a lane is said to be falling behind (5 s).
BACKLOG_WARN_FRAMES = 250


@dataclass(frozen=True, slots=True)
class _Work:
    """One step for a lane's recognition worker: audio to hear, or a turn's end."""

    kind: str  # "hear" or "end"
    timestamp_us: int = 0
    pcm: bytes = b""


@dataclass
class _Ask:
    """One typed question, from ``ask.start`` until it is recorded."""

    ask_id: str
    question: str
    #: Transcript time it was asked at, for the export.
    at: float
    started: float
    text: str = ""
    tokens: int = 0
    ttft_ms: int | None = None
    #: None while the answer is being written.
    reason: str | None = None


async def consume(
    stream,
    *,
    first_token_s: float,
    total_s: float,
    started: float,
    on_chunk,
    what: str,
) -> None:
    """Read a model stream to its end, under two deadlines.

    Two, because the failures differ. Nothing at all means a stuck or
    overloaded model; stopping mid-sentence means a dropped connection. Both
    end the generation rather than leaving the console saying "writing…".
    ``on_chunk(chunk, index)`` is awaited for each piece of text.
    """
    index = 0
    try:
        while True:
            budget = (
                first_token_s
                if index == 0
                else total_s - (time.perf_counter() - started)
            )
            if budget <= 0:
                raise TimeoutError(f"{what} exceeded its {total_s:.0f}s deadline")
            try:
                chunk = await asyncio.wait_for(anext(stream), timeout=budget)
            except StopAsyncIteration:
                return
            except TimeoutError as exc:
                stage = "its first token" if index == 0 else "a further token"
                raise TimeoutError(f"the model stopped before {stage}") from exc
            await on_chunk(chunk, index)
            index += 1
    finally:
        # Closing the stream closes the request under it, which is what tells
        # the model server to stop working on an abandoned generation.
        with contextlib.suppress(Exception):
            await stream.aclose()


@dataclass
class Core:
    profiles: ProfileStore
    recognizer: Recognizer
    generator: HintGenerator
    token: str
    #: Abandon a hint that has not produced its first token, or has not
    #: finished, by these deadlines. Both are generous against the one-second
    #: budget: they exist to catch a stuck model, not to enforce quality.
    hint_deadline_s: float = HINT_DEADLINE_S
    first_token_deadline_s: float = HINT_FIRST_TOKEN_DEADLINE_S
    #: Per-lane voice activity. ``None`` disables end-of-turn detection, which
    #: leaves hints manual -- everything else still works.
    detectors: dict[str, Detector] | None = None
    #: Keeps the far voice, played through loudspeakers, out of the mic lane.
    #: ``None`` leaves the mic lane as captured.
    bleed: BleedGate | None = None
    #: Recorded sessions. Disabled unless configured, because a tool that
    #: writes every conversation to disk unasked is not one to trust.
    history: HistoryStore | None = None
    #: Most characters of transcript a hint carries (about 3k tokens). Past it the
    #: window moves forward; see ``hint_window``. 0 sends everything.
    transcript_budget_chars: int = 12000
    #: Gates on a speculative hint (AUDIT D8). All off by default: which values
    #: are worth it has to be measured on recorded calls, and a backchannel
    #: ("mm-hm") starting a generation is a cost only that measurement can price.
    #: A far turn shorter than this many words, or this many seconds, does not
    #: start one; ``speculate_skip_while_user_speaks`` holds it back while the
    #: mic lane is voiced. ``speculations_skipped`` counts what the gates stopped.
    speculate_min_words: int = 0
    speculate_min_turn_s: float = 0.0
    speculate_skip_while_user_speaks: bool = False
    #: Whether a hint starts by itself at the end of the other party's turn.
    #: The console turns it off and on mid-call (``hints.auto``); like the
    #: loudspeaker ratio it outlives a session and is not saved.
    hints_auto: bool = True
    #: Questions typed into the console. ``None`` uses the hint generator when
    #: it can answer them (both shipped backends can).
    assistant: Assistant | None = None
    #: What the assistant remembers of a long call: notes on the oldest part,
    #: the rest word for word. See ``core.session.memory``.
    memory: ConversationMemory = field(default_factory=ConversationMemory)
    #: The context the model server was started with, as declared in
    #: ``[llm] context_tokens``. 0 means not declared. Used only to size the
    #: warning about long profiles.
    context_tokens: int = 0
    ask_deadline_s: float = ASK_DEADLINE_S
    ask_first_token_deadline_s: float = ASK_FIRST_TOKEN_DEADLINE_S
    summary_deadline_s: float = SUMMARY_DEADLINE_S
    compact_retry_s: float = COMPACT_RETRY_S
    #: Monotonic seconds. Injectable so tests can move time without sleeping.
    clock: Callable[[], float] = time.monotonic
    #: Devices the core captures itself (``core.devices``). ``None`` when this
    #: machine has no PulseAudio-compatible server, or capture is configured
    #: off: lanes then come only from ``susurro-capture``.
    devices: DeviceManager | None = None
    #: Free disk space, in bytes, below which audio recording stops by itself
    #: (``[session] audio_min_free_mb``). The transcript keeps being recorded.
    audio_min_free_bytes: int = 1024 * 1_000_000
    #: The model configuration: core.toml plus what the console saved over
    #: it. The default describes the fakes a test core runs with.
    models: ModelSettings = field(default_factory=ModelSettings)
    #: ``[server] models_editable``: whether the console may change models.
    models_editable: bool = True
    #: HTTP transport for ``models.check``'s probes; ``None`` is the network.
    #: Tests put a fake server here, as ``tests/test_check.py`` does.
    probe_transport: Any = None

    state: SessionState = field(default_factory=SessionState)
    decoder: LaneDecoder = field(default_factory=LaneDecoder, init=False)
    consoles: set[ServerConnection] = field(default_factory=set, init=False)
    transcript: list[str] = field(default_factory=list, init=False)
    _hint_task: asyncio.Task[None] | None = field(default=None, init=False)
    #: What started the hint currently in flight, so that speech resuming can
    #: cancel a speculative hint without touching one the user asked for.
    _hint_trigger: str | None = field(default=None, init=False)
    _recording: Recording | None = field(default=None, init=False)
    #: What the live session writes to disk (``p.RECORD_LEVELS``), what the
    #: console chose for the next one (``None``: the configuration decides),
    #: and the audio writer while audio is on. Audio runs at most once per
    #: session, so a session's audio is one stretch of the clock.
    _record_level: str = field(default="off", init=False)
    _record_choice: str | None = field(default=None, init=False)
    _audio: AudioRecorder | None = field(default=None, init=False)
    _audio_used: bool = field(default=False, init=False)
    _background: set[asyncio.Future[None]] = field(default_factory=set, init=False)
    #: When each in-flight hint was asked for, and how long until its first
    #: token arrived. This is the number the product lives on -- M2's gate is
    #: stated in it -- and until now nothing measured it.
    _hint_started: dict[str, float] = field(default_factory=dict, init=False)
    _hint_ttft: dict[str, int] = field(default_factory=dict, init=False)
    #: Recognition runs on a worker thread, and one at a time. Whisper takes
    #: hundreds of milliseconds per pass -- on the event loop that stalls audio
    #: ingestion and the console with it -- and a model is not safe to call
    #: from two threads at once.
    _recognizer_lock: asyncio.Lock = field(default_factory=asyncio.Lock, init=False)
    # Held by a model change from its check to its swap, and by a start from
    # warmup to live: a change cannot land in a call that is starting, and two
    # changes cannot interleave.
    _models_lock: asyncio.Lock = field(default_factory=asyncio.Lock, init=False)
    _stt_status: str = field(default="ready", init=False)
    #: Whether the model server answered the last time anything asked it.
    #: Reported in `state`, which said "ready" unconditionally until a session
    #: was started against a model server that was not running.
    _llm_status: str = field(default="unknown", init=False)
    _hint_text: dict[str, str] = field(default_factory=dict, init=False)
    #: Finals of the live session, kept so a console that reconnects can be
    #: given them again, and the mode of the hint in flight for the same reason.
    _finals: list[Segment] = field(default_factory=list, init=False)
    #: Speculative hints the D8 gates held back, since the core started.
    speculations_skipped: int = field(default=0, init=False)
    _hint_mode: str | None = field(default=None, init=False)
    #: First transcript line a hint carries. See ``hint_window``.
    _window_start: int = field(default=0, init=False)
    #: ``models.check`` runs in the background, one at a time, and answers the
    #: console that asked; it is dropped if that console goes away.
    _check_task: asyncio.Task[None] | None = field(default=None, init=False)
    _check_owner: ServerConnection | None = field(default=None, init=False)
    #: Where each model endpoint is, by URL: resolving a name can take seconds,
    #: so it is done once and when the console saves or tests.
    _localities: dict[str, str] = field(default_factory=dict, init=False)
    #: Checkpoints are written one at a time, so an older snapshot cannot land
    #: after a newer one.
    _checkpoint_lock: asyncio.Lock = field(default_factory=asyncio.Lock, init=False)
    _refusals_logged: dict[str, float] = field(default_factory=dict, init=False)
    #: Per lane: frames held back while nobody is speaking, and how many frames
    #: the lane has delivered. See ``route_audio``.
    _preroll: dict[str, deque[tuple[int, bytes]]] = field(default_factory=dict, init=False)
    #: The session timeline: when it began, and each lane's last stamp. See
    #: ``stamp``.
    _session_t0: float | None = field(default=None, init=False)
    _lane_clock_us: dict[str, int] = field(default_factory=dict, init=False)
    #: Questions of the live session, in order, kept so a console that
    #: reconnects gets the thread back and a follow-up gets the last answers.
    _asks: list[_Ask] = field(default_factory=list, init=False)
    #: Notes the user typed during the live session, for consoles that
    #: reconnect. The recording keeps its own copy.
    _user_notes: list[UserNote] = field(default_factory=list, init=False)
    _ask_task: asyncio.Task[None] | None = field(default=None, init=False)
    #: One summary at a time, and only while the model is otherwise idle.
    _compact_task: asyncio.Task[None] | None = field(default=None, init=False)
    _compact_retry_at: float = field(default=0.0, init=False)
    #: A failing summarizer is reported once, not on every retry.
    _compact_failure_reported: bool = field(default=False, init=False)
    #: Lanes fed by ``devices``: each one's recognition queue and worker.
    _local_lanes: dict[str, tuple[asyncio.Queue[_Work | None], asyncio.Task[None]]] = field(
        default_factory=dict, init=False
    )

    # -- auth --------------------------------------------------------------- #

    def authorized(self, path: str) -> bool:
        query = parse_qs(urlparse(path).query)
        supplied = query.get("token", [""])[0]
        # compare_digest rather than ==: token comparison should not leak its
        # length or its first differing byte through timing.
        return hmac.compare_digest(supplied, self.token)

    async def refuse(self, connection: ServerConnection, endpoint: str) -> None:
        """Close a connection whose token is wrong, and say so in the log.

        Without the log line, a console opened without its token sits on
        "reconnecting" while the core looks healthy.
        """
        supplied = parse_qs(urlparse(connection.request.path).query).get("token", [""])[0]
        reason = "wrong" if supplied else "missing"
        now = time.monotonic()
        last = self._refusals_logged.get(endpoint)
        if last is None or now - last >= REFUSAL_LOG_INTERVAL_S:
            self._refusals_logged[endpoint] = now
            log.warning(
                "refused /%s connections: token %s; open the console URL printed at startup",
                endpoint,
                reason,
            )
        await connection.close(CLOSE_UNAUTHORIZED, "unauthorized")

    # -- fan-out ------------------------------------------------------------ #

    async def broadcast(self, message: str) -> None:
        if not self.consoles:
            return
        await asyncio.gather(
            *(self._send(console, message) for console in tuple(self.consoles)),
            return_exceptions=True,
        )

    async def _send(self, console: ServerConnection, message: str) -> None:
        with contextlib.suppress(websockets.exceptions.ConnectionClosed):
            await console.send(message)

    def profiles_event(self) -> str:
        entries = []
        for profile_id in self.profiles.list_ids():
            try:
                profile = self.profiles.load(profile_id)
            except ProfileError as exc:
                # One unreadable file must not hide the rest. The console shows
                # what loaded; the log says what did not.
                log.warning("skipping profile %s: %s", profile_id, exc)
                continue
            entries.append(
                {
                    "id": profile.id,
                    "label": profile.label,
                    "language": profile.language,
                    "mode": profile.mode,
                    "chars": len(profile.preamble()),
                }
            )
        return p.profiles(entries, budget_chars=self.profile_budget_chars())

    def profile_budget_chars(self) -> int | None:
        """How long a profile can be before long calls lose room. An estimate.

        The declared context (``[llm] context_tokens``) times four characters
        per token, less what the question memory may take (its notes and its
        word-for-word cap). Four characters per token is a rule of thumb, not a
        measurement; the core does not ask the model server what its context
        really is. ``None`` when no context size was declared, ``0`` when the
        memory alone already exceeds it.
        """
        if self.context_tokens <= 0:
            return None
        budget = (
            self.context_tokens * 4
            - self.memory.notes_chars
            - self.memory.literal_cap_chars
        )
        return max(0, budget)

    def require_history(self) -> HistoryStore:
        if self.history is None or not self.history.writable:
            raise HistoryError(
                "recording is disabled; enable [session] record in the core's "
                "configuration"
            )
        return self.history

    def require_devices(self) -> DeviceManager:
        if self.devices is None:
            raise DeviceError(
                "this core does not capture devices itself: no PulseAudio-compatible "
                "server here, or [capture] local = false. Use susurro-capture."
            )
        return self.devices

    def sessions_event(self) -> str:
        history = self.history
        if history is None or not history.writable:
            return p.sessions([], recording=False)
        return p.sessions(
            history.list_sessions(),
            recording=history.enabled,
            record_default=history.default_level,
            record_from_console=history.from_console,
            disk=history.disk(),
        )

    def helper(self) -> Assistant | None:
        """Whatever answers questions: the configured assistant, else the hint
        generator if it can."""
        if self.assistant is not None:
            return self.assistant
        if isinstance(self.generator, Assistant):
            return self.generator
        return None

    def context_event(self) -> str:
        return p.context(
            notes=len(self.memory.notes),
            literal_lines=len(self.memory.literal),
            compacting=self._compact_task is not None,
            omitted=self.memory.view().omitted,
        )

    def state_event(self) -> str:
        return p.state(
            session=self.state.phase.value,
            stt=self._stt_status,
            llm=self._llm_status,
            lanes=dict(self.state.lanes),
            bleed_ratio=self.bleed.ratio if self.bleed is not None else 0.0,
            hints_auto=self.hints_auto,
            recording=self._record_level,
        )

    # -- long calls ------------------------------------------------------------ #

    def hint_window(self) -> tuple[str, ...]:
        """The transcript lines a hint carries.

        Every hint used to send the whole transcript, so an hour-long call would
        outgrow the model's context. The window is a suffix of whole lines.
        It holds still while the transcript fits the budget, so the prompt keeps
        the same start and the server's prefix cache survives from hint to
        hint. When the budget is exceeded it jumps forward to keep about half of
        it: one cache miss, then a long quiet stretch. Trimming a little on
        every hint would move the start of the prompt each time and make the
        cache useless. The last line is always kept, however long.
        """
        lines = self.transcript
        if not lines:
            return ()
        budget = self.transcript_budget_chars
        start = min(self._window_start, len(lines) - 1)
        if budget > 0 and sum(len(line) + 1 for line in lines[start:]) > budget:
            kept, new = 0, len(lines)
            while new > 0 and kept + len(lines[new - 1]) + 1 <= budget // 2:
                kept += len(lines[new - 1]) + 1
                new -= 1
            start = max(start, min(new, len(lines) - 1))
            log.info("transcript window moved to line %d of %d", start, len(lines))
        self._window_start = start
        return tuple(lines[start:])

    def reset_hint_window(self) -> None:
        self._window_start = 0

    async def checkpoint(self) -> None:
        """Write the recording as it stands.

        It used to be written only by session.stop, so a crash, a Ctrl-C or a
        power cut lost the whole call. A snapshot goes to the same file every
        time (atomically), so an interrupted call leaves everything up to the
        last final or hint, and stopping later still leaves one file.
        """
        recording = self._recording
        if recording is None or self.history is None or not self.history.writable:
            return
        if not (recording.lines or recording.hints or recording.user_notes):
            return
        snapshot = dataclasses.replace(
            recording,
            lines=list(recording.lines),
            hints=list(recording.hints),
            user_notes=list(recording.user_notes),
        )
        async with self._checkpoint_lock:
            try:
                await asyncio.to_thread(self.history.save, snapshot)
            except (HistoryError, OSError):
                log.warning("could not checkpoint the session recording", exc_info=True)

    # -- capture endpoint ---------------------------------------------------- #

    async def handle_capture(self, connection: ServerConnection) -> None:
        if not self.authorized(connection.request.path):
            await self.refuse(connection, "capture")
            return

        try:
            hello = p.Hello.from_json(await connection.recv())
        except p.ProtocolError as exc:
            await connection.send(p.error_for(exc))
            await connection.close(CLOSE_PROTOCOL, exc.code)
            return

        lane = hello.lane
        try:
            self.state.lane_up(lane)
        except TransitionError as exc:
            await connection.send(p.error("lane_busy", str(exc)))
            await connection.close(CLOSE_PROTOCOL, "lane_busy")
            return

        await connection.send(p.ready())
        await self.broadcast(self.state_event())
        log.info("lane %s connected (%s)", lane, hello.client)

        # Reading and recognizing are separate jobs. This loop only decodes and
        # queues; a worker does the slow part. When the loop itself awaited the
        # recognizer it stopped reading whenever Whisper was slow, the
        # websocket library stopped answering pings with it, and a recorded call
        # lost both lanes to a keepalive timeout while the model server was
        # merely behind.
        pending, worker = self._open_lane_queue(lane)
        try:
            async for message in connection:
                if isinstance(message, str):
                    await connection.send(
                        p.error("malformed_frame", "expected a binary audio frame")
                    )
                    continue
                try:
                    frame = p.AudioFrame.decode(message)
                except p.MalformedFrame as exc:
                    await connection.send(p.error_for(exc))
                    continue
                if not self.state.accepts_audio:
                    # Frames before session.start are dropped rather than
                    # buffered: there is no prefilled cache to transcribe into
                    # yet, and a buffer would only delay the discovery.
                    continue
                try:
                    pcm = self.decoder.decode(lane, frame.payload)
                except DecodeError as exc:
                    # One corrupt packet is not worth dropping the lane for.
                    await connection.send(p.error(exc.code, str(exc)))
                    continue
                await self._ingest(lane, pending, pcm)
        except websockets.exceptions.ConnectionClosed:
            pass
        finally:
            await self._close_lane_queue(lane, pending, worker)
            log.info("lane %s disconnected", lane)
            if self.devices is not None:
                await self.devices.lane_released(lane)

    # -- lane plumbing, shared by capture clients and local devices ------------ #

    def _open_lane_queue(
        self, lane: p.Lane
    ) -> tuple[asyncio.Queue[_Work | None], asyncio.Task[None]]:
        pending: asyncio.Queue[_Work | None] = asyncio.Queue()
        return pending, asyncio.create_task(self._recognize_lane(lane, pending))

    async def _ingest(
        self, lane: p.Lane, pending: asyncio.Queue[_Work | None], pcm: bytes
    ) -> None:
        """Admit one decoded frame and queue what the recognizer should do.

        Stamped here, on arrival, not when the worker gets to it: a backlog
        must not shift the audio's place on the timeline. The bleed gate and
        voice activity run here too, on arrival (AUDIT D6): behind a slow
        decode they would judge frames that are already seconds old.
        """
        try:
            for work in await self.admit(lane, pcm, self.stamp(lane)):
                pending.put_nowait(work)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - one bad frame must not end the lane
            log.exception("lane %s: audio admission failed", lane)

    async def _close_lane_queue(
        self,
        lane: p.Lane,
        pending: asyncio.Queue[_Work | None],
        worker: asyncio.Task[None],
    ) -> None:
        # What was already received is still transcribed before the lane is
        # closed out; the worker finishes it, then ends on the sentinel.
        pending.put_nowait(None)
        await worker
        for segment in await self.flush_lane(lane):
            await self.emit_segment(segment)
        self._preroll.pop(lane, None)
        self.state.lane_down(lane)
        await self.broadcast(self.state_event())

    async def local_lane_open(self, lane: str) -> None:
        """A device opened for ``lane`` by ``devices``. Raises LaneBusy."""
        try:
            self.state.lane_up(lane)  # type: ignore[arg-type]
        except TransitionError as exc:
            raise LaneBusy(str(exc)) from exc
        self._local_lanes[lane] = self._open_lane_queue(lane)  # type: ignore[arg-type]
        await self.broadcast(self.state_event())
        log.info("lane %s open on a local device", lane)

    async def local_lane_frame(self, lane: str, pcm: bytes) -> None:
        queued = self._local_lanes.get(lane)
        if queued is None or not self.state.accepts_audio:
            # As for a capture client: nothing is buffered before session.start.
            return
        await self._ingest(lane, queued[0], pcm)  # type: ignore[arg-type]

    async def local_lane_close(self, lane: str) -> None:
        queued = self._local_lanes.pop(lane, None)
        if queued is None:
            return
        await self._close_lane_queue(lane, *queued)  # type: ignore[arg-type]
        log.info("lane %s closed on its local device", lane)

    async def _recognize_lane(
        self, lane: p.Lane, pending: asyncio.Queue[_Work | None]
    ) -> None:
        """Work through one lane's queued audio, in order, until the sentinel."""
        warned = False
        while (work := await pending.get()) is not None:
            backlog = pending.qsize()
            if backlog > BACKLOG_WARN_FRAMES and not warned:
                log.warning(
                    "lane %s has %.0fs of audio waiting for recognition",
                    lane, backlog * p.FRAME_MS / 1000,
                )
                warned = True
            elif backlog < BACKLOG_WARN_FRAMES // 2:
                warned = False
            try:
                await self.perform(lane, work)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - one bad frame must not end the lane
                log.exception("lane %s: audio routing failed", lane)

    def stamp(self, lane: p.Lane) -> int:
        """Place a frame on the session timeline, in microseconds.

        Arrival time since ``session.start``, never earlier than one frame
        after the lane's previous stamp. So a gap (a reconnection, frames the
        client dropped) advances the clock instead of becoming lag the
        recognizer can never recover, both lanes count from the same origin,
        and a burst of frames does not squeeze audio into less time than it
        lasts.
        """
        moment = self.clock()
        if self._session_t0 is None:
            self._session_t0 = moment
        arrived_us = int((moment - self._session_t0) * 1_000_000)
        previous = self._lane_clock_us.get(lane)
        stamp = arrived_us if previous is None else max(previous + FRAME_US, arrived_us)
        self._lane_clock_us[lane] = stamp
        return stamp

    async def route_audio(
        self, lane: p.Lane, pcm: bytes, timestamp_us: int | None = None
    ) -> None:
        """Admit one frame and run whatever it asks of the recognizer, in line.

        The socket reader does these in two stages (``admit`` on arrival,
        ``perform`` in the lane's worker); this is both, for callers that have
        no queue of their own, such as the replay tool and the tests.
        """
        if timestamp_us is None:
            timestamp_us = self.stamp(lane)
        for work in await self.admit(lane, pcm, timestamp_us):
            await self.perform(lane, work)

    async def admit(self, lane: p.Lane, pcm: bytes, timestamp_us: int) -> list[_Work]:
        """Decide what the recognizer hears, and when a turn is over.

        Voice activity detection runs first and gates recognition. Without it
        the recognizer decodes every lane continuously, silence included, and
        a speech model that takes most of a second per pass cannot keep up with
        two lanes of nothing: the model server queues requests, they time out,
        and the transcript falls further behind with every second of the call.
        Silence is also what Whisper-family models invent words from.

        So frames are held while nobody is speaking, the last
        ``PREROLL_FRAMES`` of them are released when speech starts (the
        detector needs a few windows to be sure, and the first phoneme is
        already gone by then), and the utterance is closed the moment the
        detector hears it end rather than after the recognizer's own silence
        timer. With no detector configured the recognizer hears everything.

        Timestamps are the session timeline (see ``stamp``), not the client's:
        segment times must keep counting through the silence that was never
        decoded, and through gaps.

        Nothing here waits for the recognizer. What it should do comes back as
        work, to be performed in order: audio to hear, and the end of a turn,
        which closes the utterance and only then lets a hint start (the hint
        must be written against a transcript that already holds the sentence it
        answers, so that step has to wait for the decode ahead of it). The
        other party starting to talk again is acted on at once.
        """
        if self._audio is not None:
            # As it arrived, before the loudspeaker gate edits the mic lane:
            # what is listened to afterwards is what was heard, not what the
            # filter let through.
            self._audio.write(lane, timestamp_us, pcm)
        if self.bleed is not None:
            if lane == "far":
                self.bleed.far(pcm)
            elif lane == "mic":
                pcm = self.bleed.mic(pcm)

        detector = (self.detectors or {}).get(lane)
        if detector is None:
            return [_Work("hear", timestamp_us, pcm)]

        work: list[_Work] = []
        events = detector.push(pcm)
        preroll = self._preroll.setdefault(lane, deque(maxlen=PREROLL_FRAMES))
        if VadEvent.SPEECH_START in events:
            work.extend(_Work("hear", held_us, held) for held_us, held in preroll)
            preroll.clear()
        if detector.speaking:
            work.append(_Work("hear", timestamp_us, pcm))
        else:
            preroll.append((timestamp_us, pcm))
        if VadEvent.SPEECH_END in events:
            work.append(_Work("end"))
        if VadEvent.SPEECH_START in events:
            await self.react_to_voice(lane, [VadEvent.SPEECH_START])
        return work

    async def perform(self, lane: p.Lane, work: _Work) -> None:
        if work.kind == "hear":
            await self.hear(lane, work.timestamp_us, work.pcm)
            return
        # Closed here for every lane, and before anything reacts to the turn
        # ending: a speculative hint must be written against a transcript that
        # already holds the sentence it answers.
        for segment in await self.flush_lane(lane):
            await self.emit_segment(segment)
        await self.react_to_voice(lane, [VadEvent.SPEECH_END])

    async def hear(self, lane: p.Lane, timestamp_us: int, pcm: bytes) -> None:
        for segment in await self.recognize(lane, timestamp_us, pcm):
            await self.emit_segment(segment)

    async def recognize(
        self, lane: p.Lane, timestamp_us: int, pcm: bytes
    ) -> list[Segment]:
        return await self._recognizer_call(
            self.recognizer.feed, lane, timestamp_us, pcm
        )

    async def flush_lane(self, lane: p.Lane) -> list[Segment]:
        return await self._recognizer_call(self.recognizer.flush, lane)

    async def _recognizer_call(self, method, *args) -> list[Segment]:
        """Run a recognizer call on a worker thread, surviving its failures.

        A model can raise -- bad audio, an out-of-memory moment, a backend
        changing under us. Letting that propagate would drop the capture
        connection and take the lane down with it, turning a transcription
        hiccup into a dead microphone for the rest of the call. The fakes never
        raise, so nothing exercised this before.
        """
        try:
            async with self._recognizer_lock:
                return await asyncio.to_thread(method, *args)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - reported, not fatal
            log.exception("recognizer failed")
            await self.broadcast(p.error("stt_failed", str(exc)))
            return []

    async def emit_segment(self, segment: Segment) -> None:
        if segment.final:
            # Only finals reach the model, and only here. The prompt is
            # append-only so the prefix cache survives between hints.
            speaker = "them" if segment.lane == "far" else "me"
            self.transcript.append(f"{speaker}: {segment.text}")
            self.memory.add(f"{speaker}: {segment.text}")
            self._finals.append(segment)
            if self._recording is not None:
                self._recording.lines.append(
                    Line(
                        lane=segment.lane,
                        text=segment.text,
                        t=segment.t,
                        dur=segment.dur,
                        seq=segment.seq,
                    )
                )
            await self.broadcast(
                p.transcript_final(
                    segment.lane, segment.text, segment.t, segment.dur, segment.seq
                )
            )
            await self.checkpoint()
            self.maybe_compact()
        else:
            await self.broadcast(
                p.transcript_partial(segment.lane, segment.text, segment.t)
            )

    # -- console endpoint ---------------------------------------------------- #

    async def handle_console(self, connection: ServerConnection) -> None:
        if not self.authorized(connection.request.path):
            await self.refuse(connection, "console")
            return

        self.consoles.add(connection)
        # Snapshot before the first await: whatever is broadcast from here on
        # reaches this console by itself.
        finals = list(self._finals)
        live_hint = self.state.active_hint
        hint_text = self._hint_text.get(live_hint, "") if live_hint else ""
        asks = [dataclasses.replace(ask) for ask in self._asks]
        user_notes = list(self._user_notes)
        await connection.send(self.profiles_event())
        await connection.send(await self.models_event())
        await connection.send(self.state_event())
        if self.devices is not None:
            await connection.send(self.devices.devices_event())
        if self.state.phase is SessionPhase.LIVE:
            # A phone whose screen locked mid-call used to come back blank.
            for segment in finals:
                await connection.send(
                    p.transcript_final(
                        segment.lane, segment.text, segment.t, segment.dur, segment.seq
                    )
                )
            if live_hint:
                await connection.send(
                    p.hint_start(
                        live_hint, self._hint_trigger or "manual",  # type: ignore[arg-type]
                        self._hint_mode or "conversational",  # type: ignore[arg-type]
                    )
                )
                if hint_text:
                    await connection.send(p.hint_delta(live_hint, hint_text))
            # The question thread too: it is the part of the screen someone
            # would most want back.
            for ask in asks:
                await connection.send(p.ask_start(ask.ask_id, ask.question))
                if ask.text:
                    await connection.send(p.ask_delta(ask.ask_id, ask.text))
                if ask.reason is not None:
                    await connection.send(
                        p.ask_end(
                            ask.ask_id, ask.reason,  # type: ignore[arg-type]
                            tokens=ask.tokens, ttft_ms=ask.ttft_ms,
                        )
                    )
            for note in user_notes:
                await connection.send(p.note(note.note_id, note.text, note.t))
            await connection.send(self.context_event())
        elif user_notes:
            # The notes of the last session outlive Stop, so a console that
            # connects afterwards can still show and export them.
            await connection.send(self._notes_event(user_notes))
        try:
            async for message in connection:
                try:
                    command = p.parse_console_command(message)
                except p.ProtocolError as exc:
                    await connection.send(p.error_for(exc))
                    continue
                await self.dispatch(command, connection)
        except websockets.exceptions.ConnectionClosed:
            pass
        finally:
            self.consoles.discard(connection)
            if self._check_owner is connection and self._check_task is not None:
                self._check_task.cancel()
            if self.devices is not None:
                await self.devices.unwatch(connection)

    async def dispatch(self, command: Any, connection: ServerConnection) -> None:
        try:
            match command:
                case p.SessionConfig(
                    profile_id=profile_id, language=lang, mode=mode, record=record
                ):
                    profile = self.profiles.load(profile_id)
                    if profile.language != lang:
                        raise ProfileError(
                            f"profile {profile_id!r} is {profile.language!r}, "
                            f"session.config asked for {lang!r}"
                        )
                    if record is not None:
                        self.require_console_recording()
                    self.state.configure(profile_id, lang, mode)
                    self._record_choice = record
                case p.ProfilesRequest():
                    await connection.send(self.profiles_event())
                    return
                case p.SessionsRequest():
                    await connection.send(self.sessions_event())
                    return
                case p.SessionExport(session_id=session_id):
                    recording = self.require_history().load(session_id)
                    await connection.send(
                        p.export(session_id, render_markdown(recording))
                    )
                    return
                case p.SessionLoad(session_id=session_id):
                    recording = self.require_history().load(session_id)
                    await connection.send(p.session(recording.to_dict()))
                    return
                case p.SessionDelete(session_id=session_id):
                    self.refuse_if_recording_into(session_id)
                    self.require_history().delete(session_id)
                    await connection.send(self.sessions_event())
                    return
                case p.SessionDeleteAudio(session_id=session_id):
                    self.refuse_if_recording_into(session_id)
                    self.require_history().delete_audio(session_id)
                    await self.broadcast(self.sessions_event())
                    return
                case p.RecordingSet(level=level):
                    await self.set_recording(level)
                case p.ProfileRequest(profile_id=profile_id):
                    profile = self.profiles.load(profile_id)
                    await connection.send(p.profile(profile.to_dict()))
                    return
                case p.ProfileSave() as command:
                    await self.save_profile(command)
                    await connection.send(self.profiles_event())
                    await self.broadcast(self.profiles_event())
                    return
                case p.ProfileDelete(profile_id=profile_id):
                    await self.delete_profile(profile_id)
                    await connection.send(self.profiles_event())
                    await self.broadcast(self.profiles_event())
                    return
                case p.ProfilePreview(context=context):
                    draft = Profile(
                        id="preview", label="preview", language="en",
                        mode="conversational", context=context,
                    )
                    await connection.send(p.preamble(draft.preamble()))
                    return
                case p.SessionStart():
                    await self.start_session()
                case p.SessionStop():
                    # Cancel first: state.stop() clears active_hint, and a
                    # cancel that finds no active hint would orphan the task
                    # (it kept streaming and holding the model after stop).
                    await self.cancel_hint()
                    await self.cancel_ask()
                    await self.cancel_compaction()
                    self.state.stop()
                    await self.finish_recording()
                    self._record_level = "off"
                    self._record_choice = None
                    self._audio_used = False
                    self.transcript.clear()
                    self._finals.clear()
                    self.reset_hint_window()
                    self.memory.reset()
                    self._asks.clear()
                    # Notes are kept: they stay until the next Start or
                    # `notes.clear`, so they can be exported after Stop.
                case p.HintRequest(mode=mode):
                    await self.request_hint(mode)
                    return
                case p.HintCancel(hint_id=hint_id):
                    await self.cancel_hint(hint_id)
                    return
                case p.AskRequest(question=question):
                    await self.request_ask(question)
                    return
                case p.AskCancel(ask_id=ask_id):
                    await self.cancel_ask(ask_id)
                    return
                case p.DevicesOpen():
                    await self.require_devices().watch(connection)
                    return
                case p.DevicesClose():
                    await self.require_devices().unwatch(connection)
                    return
                case p.DevicesSelect(lane=lane, source=source):
                    # Allowed live: changing device mid-call without losing the
                    # session is the point (2026-11-23).
                    await self.require_devices().select(lane, source)
                    log.info("lane %s set to %s from the console", lane, source)
                    return
                case p.DevicesProbe():
                    await self.require_devices().probe()
                    return
                case p.BleedSet(ratio=ratio):
                    # Allowed live: that is when the far voice shows up in the
                    # user's lane. Frames already decoded stay as they are.
                    if self.bleed is None:
                        self.bleed = BleedGate(ratio=ratio)
                    else:
                        self.bleed.ratio = ratio
                    log.info("bleed ratio set to %g from the console", ratio)
                case p.HintsAuto(enabled=enabled):
                    self.hints_auto = enabled
                    # Off means now: a hint already being written because the
                    # other party paused is dropped. One the user asked for
                    # finishes.
                    if not enabled and self._hint_trigger == "speculative":
                        await self.cancel_hint()
                    log.info("automatic hints %s from the console", "on" if enabled else "off")
                case p.NoteAdd(text=text):
                    await self.add_note(text)
                    return
                case p.NotesClear():
                    await self.clear_notes()
                    return
                case p.ModelsRequest():
                    await connection.send(await self.models_event())
                    return
                case p.ModelsSave() as command:
                    await self.save_models(command)
                case p.ModelsReset():
                    await self.reset_models()
                case p.ModelsCheck(draft=draft):
                    await self.check_models(draft, connection)
                    return
        except (
            TransitionError,
            ProfileError,
            HistoryError,
            AskUnavailable,
            DeviceError,
            RecordingRefused,
            ModelsError,
            ModelsRefused,
        ) as exc:
            await connection.send(p.error(exc.code, str(exc)))
            return
        await self.broadcast(self.state_event())

    # -- what is written to disk ------------------------------------------------ #

    def require_console_recording(self) -> None:
        if self.history is None or not self.history.from_console:
            raise RecordingRefused(
                "the console may not choose what is recorded here "
                "([session] record_from_console = false); the configuration decides"
            )

    def refuse_if_recording_into(self, session_id: str) -> None:
        if self._recording is not None and self._recording.session_id == session_id:
            raise TransitionError(
                f"session {session_id!r} is being recorded right now; stop it first"
            )

    async def set_recording(self, level: str) -> None:
        """Change what the live session writes, without stopping it.

        Lowering is always allowed, because the other party asking not to be
        recorded has to be honoured mid-call. Raising starts from now: a
        transcript turned on late is given the lines already spoken (the core
        has them), audio cannot be, so its file starts at this moment. Audio
        runs at most once per session, so its file is one stretch of the clock.
        """
        if self.state.phase is not SessionPhase.LIVE:
            raise TransitionError(
                "recording.set changes a live session; before Start, choose with "
                "session.config"
            )
        self.require_console_recording()
        current = self._record_level
        if level == current:
            return
        order = p.RECORD_LEVELS
        if order.index(level) < order.index(current):
            if current == "audio":
                await self.stop_audio()
                self._record_level = "transcript"
                await self.checkpoint()
            if level == "off":
                await self.finish_recording()
                self._record_level = "off"
            log.info("recording lowered to %s from the console", level)
            return
        if level == "audio" and self._audio_used:
            raise RecordingRefused(
                "audio was already recorded and turned off in this session; a "
                "session's audio is one stretch, so it cannot be turned on again"
            )
        if current == "off":
            self._recording = self.late_recording()
            self._record_level = "transcript"
            await self.checkpoint()
        if level == "audio":
            self.start_audio()
        log.info("recording raised to %s from the console", level)

    def late_recording(self) -> Recording:
        """A recording begun mid-call, holding what was said so far."""
        elapsed = self.clock() - self._session_t0 if self._session_t0 is not None else 0.0
        started = datetime.now(UTC) - timedelta(seconds=elapsed)
        recording = Recording(
            session_id=now().replace(":", "-"),
            profile_id=self.state.profile_id or "",
            language=self.state.language or "",
            mode=self.state.mode or "",
            started_at=started.isoformat(timespec="seconds"),
        )
        recording.lines.extend(
            Line(segment.lane, segment.text, segment.t, segment.dur, segment.seq)
            for segment in self._finals
        )
        recording.user_notes.extend(self._user_notes)
        return recording

    def start_audio(self) -> None:
        """Start writing both lanes' audio, from this moment of the session."""
        recording = self._recording
        if recording is None or self.history is None:
            return
        t0_us = 0
        if self._session_t0 is not None:
            t0_us = max(0, int((self.clock() - self._session_t0) * 1_000_000))
        loop = asyncio.get_running_loop()

        def on_problem(reason: str) -> None:
            loop.call_soon_threadsafe(self._schedule_audio_problem, reason)

        self._audio = AudioRecorder(
            self.history.audio_dir(recording.session_id),
            t0_us,
            min_free_bytes=self.audio_min_free_bytes,
            on_problem=on_problem,
        )
        self._audio_used = True
        self._record_level = "audio"
        t0 = round(t0_us / 1_000_000, 3)
        # Provisional until the audio stops: a core that dies mid-call still
        # leaves a session that says it has audio, and from when.
        recording.audio = {"lanes": ["mic", "far"], "rate": p.SAMPLE_RATE,
                           "t0": t0, "t1": t0, "bytes": 0}
        log.info("recording audio to %s", self.history.audio_dir(recording.session_id))

    async def stop_audio(self) -> None:
        """Finish the audio files and note in the recording what they hold."""
        recorder, self._audio = self._audio, None
        if recorder is None:
            return
        span = await asyncio.to_thread(recorder.close)
        if self._recording is not None:
            self._recording.audio = span.to_dict()

    def _schedule_audio_problem(self, reason: str) -> None:
        task = asyncio.ensure_future(self._audio_problem(reason))
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def _audio_problem(self, reason: str) -> None:
        """Audio stopped by itself (a full disk): keep the transcript going."""
        if self._audio is None or self._audio.problem is None:
            return
        await self.stop_audio()
        if self._record_level == "audio":
            self._record_level = "transcript"
        await self.checkpoint()
        await self.broadcast(p.error("history_failed", reason))
        await self.broadcast(self.state_event())

    async def add_note(self, text: str) -> None:
        """Keep a note the user typed, stamped on the transcript's clock.

        Refused outside a live session: there is no timeline to put it on, and
        no recording to keep it in.
        """
        if self.state.phase is not SessionPhase.LIVE:
            raise TransitionError("notes can only be added during a live session")
        t0 = self._session_t0
        t = round(self.clock() - t0, 2) if t0 is not None else 0.0
        note = UserNote(note_id=f"n-{len(self._user_notes) + 1}", text=text, t=t)
        self._user_notes.append(note)
        if self._recording is not None:
            self._recording.user_notes.append(note)
        await self.broadcast(p.note(note.note_id, note.text, note.t))
        await self.checkpoint()

    @staticmethod
    def _notes_event(notes: list[UserNote]) -> str:
        return p.notes([(n.note_id, n.text, n.t) for n in notes])

    # -- models ---------------------------------------------------------------- #

    async def endpoint_locality(self, url: str) -> str:
        """``local`` or ``remote`` for a model URL, resolved off the loop."""
        if url not in self._localities:
            try:
                where = await asyncio.wait_for(asyncio.to_thread(locality, url), LOCALITY_TIMEOUT_S)
            except TimeoutError:
                where = "remote"  # in doubt, remote
            self._localities[url] = where
        return self._localities[url]

    async def _slot_localities(self, config: dict[str, Any]) -> dict[str, str]:
        out = {}
        for slot, url in endpoints(config).items():
            out[slot] = await self.endpoint_locality(url) if url else "local"
        return out

    async def models_event(self) -> str:
        localities = await self._slot_localities(self.models.effective())
        return p.models(
            editable=self.models_editable,
            overlay=self.models.overlay_state(),
            context_tokens=self.context_tokens,
            profile_budget_chars=self.profile_budget_chars(),
            **self.models.public(localities),
        )

    def _refuse_model_change(self) -> None:
        if not self.models_editable:
            raise ModelsRefused(
                "models cannot be changed from the console here "
                "([server] models_editable = false)"
            )
        if self.state.phase is SessionPhase.LIVE:
            raise TransitionError(
                "models can't change during a call: the prompt is already loaded in "
                "the model. Stop the session first."
            )

    async def save_models(self, command: p.ModelsSave) -> None:
        """Point the core at the models the console chose.

        Nothing changes unless everything works: the new backends are built
        first, then the overlay written, then swapped in. A remote endpoint
        needs ``confirm_remote``, checked here and not only in the console,
        because the token is all it takes to send this command.
        """
        async with self._models_lock:
            self._refuse_model_change()
            overlay = self.models.staged(command.stt, command.llm, command.assistant)
            config = self.models.effective(overlay)
            remote = {
                slot: url for slot, url in endpoints(config).items()
                if url and await self.endpoint_locality(url) == "remote"
            }
            if remote and not command.confirm_remote:
                raise ModelsRefused(
                    "remote model endpoint needs explicit confirmation: "
                    + ", ".join(f"{slot} at {url}" for slot, url in remote.items())
                )
            built = self._build_models(config)
            self.models.commit(overlay)
            for slot, url in remote.items():
                log.warning("the %s model is outside this machine's networks: %s", slot, url)
            log.info("models changed from the console")
            await self._swap_models(config, built)

    async def reset_models(self) -> None:
        """Back to what core.toml says."""
        async with self._models_lock:
            self._refuse_model_change()
            config = self.models.effective({})
            built = self._build_models(config)
            self.models.reset()
            await self._swap_models(config, built)
        log.info("models reset to the configuration file")

    def _build_models(self, config: dict[str, Any]) -> dict[str, Any]:
        """New backends for the slots whose settings changed. Raises
        ``ModelsError`` and leaves everything as it was if one cannot be built."""
        current = self.models.effective()
        built: dict[str, Any] = {}
        if config.get("stt", {}) != current.get("stt", {}):
            built["recognizer"] = build_recognizer(config.get("stt", {}))
        llm_changed = _model_keys(config.get("llm", {})) != _model_keys(current.get("llm", {}))
        if llm_changed:
            built["generator"] = build_generator(config.get("llm", {}))
        if llm_changed or assistant_config(config) != assistant_config(current):
            built["assistant"] = build_assistant(config)
        return built

    async def _swap_models(self, config: dict[str, Any], built: dict[str, Any]) -> None:
        old: list[Any] = []
        if "recognizer" in built:
            async with self._recognizer_lock:
                old.append(self.recognizer)
                self.recognizer = built["recognizer"]
        if "generator" in built:
            old.append(self.generator)
            self.generator = built["generator"]
        if "assistant" in built:
            if self.assistant is not None:
                old.append(self.assistant)
            self.assistant = built["assistant"]
        self.context_tokens = int(config.get("llm", {}).get("context_tokens", 0) or 0)
        self._llm_status = "unknown"
        for backend in old:
            await _close_backend(backend)
        await self.broadcast(await self.models_event())
        await self.broadcast(self.profiles_event())  # the profile budget follows the context

    async def check_models(
        self, draft: dict[str, dict[str, Any] | None], connection: ServerConnection
    ) -> None:
        """Test the models, or a draft, in the background.

        The checks are blocking HTTP calls that may wait up to a minute for a
        cold model; on the loop they would hold up every other command of
        this console. They send no user text, only the probes of ``--check``.
        """
        if self._check_task is not None and not self._check_task.done():
            raise ModelsRefused("a check is already running")
        current = self.models.effective()
        overlay = self.models.staged(
            draft.get("stt", current.get("stt", {})),
            draft.get("llm", current.get("llm", {})),
            draft["assistant"] if "assistant" in draft else current.get("assistant"),
        )
        config = self.models.effective(overlay)
        self._check_owner = connection
        self._check_task = asyncio.create_task(self._run_check(config, connection))

    async def _run_check(self, config: dict[str, Any], connection: ServerConnection) -> None:
        from core.check import Result, check_llm, check_stt

        languages = set()
        for profile_id in self.profiles.list_ids():
            with contextlib.suppress(ProfileError):
                languages.add(self.profiles.load(profile_id).language)
        separate = assistant_config(config)

        transport = self.probe_transport

        def run() -> list[tuple[str, Result]]:
            out = [
                ("stt", check_stt(config.get("stt", {}), languages, transport)),
                ("llm", check_llm("hints", config.get("llm", {}), transport)),
            ]
            if separate is None:
                out.append(("assistant", Result("ok", "questions", "answered by the hint model")))
            else:
                out.append(("assistant", check_llm("questions", separate, transport)))
            return out

        try:
            results = await asyncio.to_thread(run)
            places = await self._slot_localities(config)
            await self._send(connection, p.models_check([
                {
                    "slot": slot, "status": result.status.lower(), "name": result.name,
                    "detail": result.detail, "locality": places.get(slot, "local"),
                }
                for slot, result in results
            ]))
        finally:
            if self._check_owner is connection:
                self._check_owner = None

    async def clear_notes(self) -> None:
        """Forget the notes kept from the last session.

        Refused during a live session: they belong to it, and the recording is
        still collecting them.
        """
        if self.state.phase is SessionPhase.LIVE:
            raise TransitionError("notes can only be cleared when no session is live")
        self._user_notes.clear()
        await self.broadcast(self._notes_event([]))

    def record_hint(
        self,
        hint_id: str,
        mode: str,
        reason: str,
        *,
        tokens: int | None = None,
        ttft_ms: int | None = None,
    ) -> None:
        text = self._hint_text.pop(hint_id, "")
        self._hint_started.pop(hint_id, None)
        self._hint_ttft.pop(hint_id, None)
        if self._recording is None or not text:
            return
        self._recording.hints.append(
            Hint(
                hint_id=hint_id,
                trigger=self._hint_trigger or "manual",
                mode=mode,
                text=text,
                reason=reason,
                at=self._recording.lines[-1].t if self._recording.lines else 0.0,
                tokens=tokens,
                ttft_ms=ttft_ms,
            )
        )

    async def finish_recording(self) -> None:
        """Write the session out, if one was being recorded.

        A failure here is logged and swallowed. Losing a transcript is
        annoying; raising out of session.stop and leaving the core in a state
        the console cannot see would be worse.
        """
        await self.stop_audio()
        recording, self._recording = self._recording, None
        if recording is None or self.history is None:
            return
        if not (recording.lines or recording.hints or recording.user_notes):
            # Nothing was said. An empty file for every accidental start would
            # bury the sessions that matter, and neither is its audio worth
            # keeping: it is a recording of nothing, or of someone unaware.
            if recording.audio is not None:
                await asyncio.to_thread(
                    shutil.rmtree,
                    self.history.audio_dir(recording.session_id),
                    ignore_errors=True,
                )
            return
        recording.ended_at = now()
        try:
            async with self._checkpoint_lock:
                path = await asyncio.to_thread(self.history.save, recording)
            log.info("recorded session to %s", path)
        except (HistoryError, OSError):
            log.exception("could not write the session recording")

    async def delete_profile(self, profile_id: str) -> None:
        """Remove a profile, unless the live session was built from it."""
        if self.state.phase is SessionPhase.LIVE and profile_id == self.state.profile_id:
            raise TransitionError(
                f"profile {profile_id!r} is in use by the live session. "
                "Stop the session first."
            )
        self.profiles.delete(profile_id)
        log.info("deleted profile %s", profile_id)

    async def save_profile(self, command: p.ProfileSave) -> None:
        """Persist an edited profile.

        Refused for the profile the live session was built from. Its preamble
        is already prefilled into the model's cache; saving over it would leave
        the console showing text the model has never seen, with no error and no
        way to notice. Other profiles are fine to edit mid-session.
        """
        if (
            self.state.phase is SessionPhase.LIVE
            and command.profile_id == self.state.profile_id
        ):
            raise TransitionError(
                f"profile {command.profile_id!r} is in use by the live session: its "
                "context is already prefilled into the model. Stop the session first."
            )
        profile = Profile(
            id=command.profile_id,
            label=command.label,
            language=command.language,
            mode=command.mode,
            context=command.context,
        )
        try:
            self.profiles.save(profile)
        except OSError as exc:
            raise ProfileError(f"could not write profile: {exc}") from exc
        log.info("saved profile %s", profile.id)

    async def start_session(self) -> None:
        if self.state.phase is SessionPhase.IDLE:
            raise TransitionError("session.config must arrive before session.start")
        assert self.state.profile_id is not None
        profile = self.profiles.load(self.state.profile_id)

        # Load the speech model before anything says the session is live. A
        # first run downloads it, which takes minutes; doing that once audio is
        # arriving stalls the server and looks exactly like a hang.
        # Under the models lock: a model change waits until the call is live
        # (and is then refused), or this start waits until the change is done.
        async with self._models_lock:
            self._stt_status = "loading"
            await self.broadcast(self.state_event())
            try:
                async with self._recognizer_lock:
                    self.recognizer.select_language(profile.language)
                    self.recognizer.select_vocabulary(vocabulary.extract(profile.context))
                    await asyncio.to_thread(self.recognizer.warmup)
            except Exception as exc:  # noqa: BLE001 - surfaced to the console
                # With whispercpp this is "the server is not running", the likeliest
                # first-run mistake. Report it and stay configured so the user can
                # fix it and press start again; an exception escaping dispatch
                # would drop the console connection instead.
                self._stt_status = "ready"
                log.warning("the speech backend did not warm up: %s", exc)
                await self.broadcast(
                    p.error(
                        "stt_failed",
                        f"the speech backend did not start: {exc}. The session was "
                        f"not started; fix the backend and start again.",
                    )
                )
                return
            self._stt_status = "ready"

            self.state.start()
        self.transcript.clear()
        self._hint_text.clear()
        self._hint_started.clear()
        self._hint_ttft.clear()
        level = self._record_choice
        if level is None:
            level = self.history.default_level if self.history is not None else "off"
        self._record_level = "off"
        self._audio_used = False
        if level != "off":
            self._recording = Recording(
                session_id=now().replace(":", "-"),
                profile_id=profile.id,
                language=profile.language,
                mode=profile.mode,
                started_at=now(),
            )
            self._record_level = "transcript"
        self.transcript.clear()
        self._finals.clear()
        self.reset_hint_window()
        self.memory.reset()
        self._asks.clear()
        self._user_notes.clear()
        self._compact_retry_at = 0.0
        self._compact_failure_reported = False
        self.recognizer.reset()
        self.decoder.reset()
        for detector in (self.detectors or {}).values():
            detector.reset()
        if self.bleed is not None:
            self.bleed.reset()
        self._preroll.clear()
        self._session_t0 = self.clock()
        self._lane_clock_us.clear()
        if level == "audio":
            self.start_audio()
        # Once per session, not once per hint. This is the whole latency
        # argument in one line.
        #
        # It is also the first thing that talks to the model server, so it is
        # the earliest a dead one can be noticed. A failure does not stop the
        # session -- the audio path is still worth having, and the server may
        # come back -- but it is reported rather than left for the user to
        # discover mid-call.
        # A separately configured assistant gets the same preamble, at the same
        # time: its questions and notes start with the hint's system message,
        # and on its own server nothing else will have put that in the cache.
        # Its failure is only logged; a question reports its own.
        prefills = [self.generator.prefill(profile.preamble(), profile.language)]
        separate = self.assistant
        if separate is not None and separate is not self.generator and hasattr(
            separate, "prefill"
        ):
            prefills.append(separate.prefill(profile.preamble(), profile.language))
        results = await asyncio.gather(*prefills, return_exceptions=True)
        if len(results) > 1 and isinstance(results[1], Exception):
            log.warning("the assistant's model server did not answer: %s", results[1])
        try:
            if isinstance(results[0], BaseException):
                raise results[0]
            self._llm_status = "ready"
        except Exception as exc:  # noqa: BLE001 - surfaced to the console
            self._llm_status = "unavailable"
            log.warning("the model server did not answer: %s", exc)
            await self.broadcast(
                p.error(
                    "llm_unavailable",
                    f"the model server did not answer: {exc}. Transcription will "
                    f"work; hints will not until it is back.",
                )
            )

    # -- voice activity -------------------------------------------------------- #

    async def react_to_voice(self, lane: p.Lane, events: list[VadEvent]) -> None:
        """Turn per-lane speech boundaries into hint lifecycle decisions.

        Only the ``far`` lane matters here. The user talking is not a reason to
        write them a hint, and it is not a reason to throw one away either --
        people think out loud while reading.
        """
        for event in events:
            if lane != "far":
                continue
            if event is VadEvent.SPEECH_START:
                # Only a speculative hint is abandoned. One the user asked for
                # stays, because they asked for it.
                if self._hint_trigger == "speculative":
                    await self.cancel_hint()
            elif event is VadEvent.SPEECH_END:
                await self.speculate()

    async def speculate(self) -> None:
        """Start writing a hint because the other party stopped talking.

        The recognizer is flushed first. Without that, the hint would be
        generated against a transcript missing the sentence that just ended --
        the one it is supposed to answer -- because the final for it has not
        been emitted yet.
        """
        if not self.state.accepts_audio or self.state.active_hint is not None:
            return
        if not self.hints_auto:
            return
        if self.state.active_ask is not None:
            # A question the user typed is being answered. A speculative hint
            # would take the model away from it to answer something nobody
            # asked for yet.
            return
        for segment in await self.flush_lane("far"):
            await self.emit_segment(segment)
        if not self.transcript:
            return
        if self.speculation_gated():
            self.speculations_skipped += 1
            return
        await self.start_hint(self.state.mode or "conversational", "speculative")

    def speculation_gated(self) -> bool:
        """Whether the turn that just ended is too slight to answer (AUDIT D8)."""
        if self.speculate_skip_while_user_speaks:
            mic = (self.detectors or {}).get("mic")
            if mic is not None and mic.speaking:
                return True
        if not (self.speculate_min_words or self.speculate_min_turn_s):
            return False
        turn = next((s for s in reversed(self._finals) if s.lane == "far"), None)
        if turn is None:
            return False
        if len(turn.text.split()) < self.speculate_min_words:
            return True
        return turn.dur < self.speculate_min_turn_s

    # -- hints --------------------------------------------------------------- #

    async def request_hint(self, mode: str) -> None:
        await self.cancel_hint()
        # Pressing the hint key mid-answer means the conversation needs the
        # model now; the question can be asked again.
        await self.cancel_ask()
        await self.start_hint(mode, "manual")

    async def start_hint(self, mode: str, trigger: str) -> None:
        # A hint never waits behind a summary: the model server has one slot,
        # and a summary can be done later.
        await self.cancel_compaction()
        hint_id = self.state.begin_hint()
        self._hint_trigger = trigger
        self._hint_mode = mode
        # The clock starts when the hint is asked for, not when the request
        # reaches the model. Scheduling and prompt assembly are latency the
        # user waits through too.
        self._hint_started[hint_id] = time.perf_counter()
        await self.broadcast(p.hint_start(hint_id, trigger, mode))  # type: ignore[arg-type]
        self._hint_task = asyncio.create_task(self.run_hint(hint_id, mode))

    async def run_hint(self, hint_id: str, mode: str) -> None:
        context = HintContext(
            mode=mode,  # type: ignore[arg-type]
            language=self.state.language or "en",
            transcript=self.hint_window(),
        )
        tokens = 0
        started = self._hint_started.get(hint_id, time.perf_counter())

        async def on_chunk(chunk: str, index: int) -> None:
            nonlocal tokens
            if index == 0:
                self._hint_ttft[hint_id] = round((time.perf_counter() - started) * 1000)
            tokens += 1
            self._hint_text[hint_id] = self._hint_text.get(hint_id, "") + chunk
            await self.broadcast(p.hint_delta(hint_id, chunk))

        try:
            await consume(
                self.generator.stream(context),
                first_token_s=self.first_token_deadline_s,
                total_s=self.hint_deadline_s,
                started=started,
                on_chunk=on_chunk,
                what="hint",
            )
            # A stream that ends cleanly with nothing in it is not a hint. A
            # reasoning model started with thinking on puts every token in
            # reasoning_content and leaves content empty: the 2026-11-18 replay
            # got 108 "complete" hints of zero text and no ttft, silently.
            if not self._hint_text.get(hint_id, "").strip():
                raise ValueError(
                    "the model finished without any content (a reasoning model "
                    "with thinking on keeps its output out of `content`)"
                )
        except asyncio.CancelledError:
            # The cancelling side sends hint.end; sending it here too would
            # race and emit the event twice.
            raise
        except Exception as exc:  # noqa: BLE001 - surfaced to the console
            log.exception("hint %s failed", hint_id)
            self._llm_status = "unavailable"
            self.state.end_hint(hint_id)
            # Whatever was written before it failed is still recorded: a hint
            # that stopped halfway is evidence about the model, not nothing.
            self.record_hint(
                hint_id, mode, "error", tokens=tokens,
                ttft_ms=self._hint_ttft.get(hint_id),
            )
            await self.checkpoint()
            self._hint_trigger = None
            await self.broadcast(p.hint_end(hint_id, "error"))
            await self.broadcast(p.error("hint_failed", str(exc)))
            self.maybe_compact()
            return
        if self.state.end_hint(hint_id):
            self._llm_status = "ready"
            ttft_ms = self._hint_ttft.get(hint_id)
            self.record_hint(hint_id, mode, "complete", tokens=tokens, ttft_ms=ttft_ms)
            await self.checkpoint()
            self._hint_trigger = None
            await self.broadcast(
                p.hint_end(hint_id, "complete", tokens=tokens, ttft_ms=ttft_ms)
            )
            self.maybe_compact()

    async def cancel_hint(self, hint_id: str | None = None) -> None:
        # Look before taking the task: a cancel for a hint that is no longer the
        # live one must leave the live one cancellable.
        task = self._hint_task
        active = self.state.active_hint
        if hint_id is not None and hint_id != active:
            return
        self._hint_task = None
        if task is None:
            return
        if active is None:
            # Finished on its own (or already superseded): nothing to announce.
            # An unfinished one is an orphan; stop it quietly.
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
            return
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        self.state.end_hint(active)
        # A cancelled hint is still recorded: afterwards it is useful to see
        # what the thing was about to say and whether abandoning it was right.
        # Its time to first token is kept too, when it got that far -- a
        # speculative hint that was cancelled still measured the model.
        ttft_ms = self._hint_ttft.get(active)
        self.record_hint(
            active,
            self.state.mode or "conversational",
            "cancelled",
            ttft_ms=ttft_ms,
        )
        await self.checkpoint()
        self._hint_trigger = None
        await self.broadcast(p.hint_end(active, "cancelled", ttft_ms=ttft_ms))

    # -- questions ------------------------------------------------------------ #

    async def request_ask(self, question: str) -> None:
        """Answer a question typed into the console, about the call so far.

        It takes the model from a speculative hint (nobody asked for that
        one yet) and from a summary in progress, but not from a hint the user
        asked for: that one finishes, and the question waits behind it at the
        model server.
        """
        if not self.state.accepts_audio:
            raise TransitionError("questions require a live session")
        if self.helper() is None:
            raise AskUnavailable("the configured model backend cannot answer questions")
        await self.cancel_ask()
        if self._hint_trigger == "speculative":
            await self.cancel_hint()
        await self.cancel_compaction()
        ask = _Ask(
            ask_id=self.state.begin_ask(),
            question=question,
            at=self._finals[-1].t if self._finals else 0.0,
            started=time.perf_counter(),
        )
        self._asks.append(ask)
        await self.broadcast(p.ask_start(ask.ask_id, question))
        self._ask_task = asyncio.create_task(self.run_ask(ask))

    def recent_exchanges(self, before: _Ask) -> tuple[tuple[str, str], ...]:
        done = [
            (ask.question, ask.text)
            for ask in self._asks
            if ask is not before and ask.reason == "complete"
        ]
        return tuple(done[-ASK_EXCHANGES:])

    async def run_ask(self, ask: _Ask) -> None:
        helper = self.helper()
        assert helper is not None
        view = self.memory.view()
        context = AskContext(
            language=self.state.language or "en",
            question=ask.question,
            notes=view.notes,
            transcript=view.literal,
            omitted=view.omitted,
            exchanges=self.recent_exchanges(ask),
        )

        async def on_chunk(chunk: str, index: int) -> None:
            if index == 0:
                ask.ttft_ms = round((time.perf_counter() - ask.started) * 1000)
            ask.tokens += 1
            ask.text += chunk
            await self.broadcast(p.ask_delta(ask.ask_id, chunk))

        try:
            await consume(
                helper.answer(context),
                first_token_s=self.ask_first_token_deadline_s,
                total_s=self.ask_deadline_s,
                started=ask.started,
                on_chunk=on_chunk,
                what="answer",
            )
            if not ask.text.strip():
                raise ValueError("the model finished without any content")
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - surfaced to the console
            log.exception("question %s failed", ask.ask_id)
            self._llm_status = "unavailable"
            self.state.end_ask(ask.ask_id)
            self._ask_task = None
            await self.finish_ask(ask, "error")
            await self.broadcast(p.error("ask_failed", str(exc)))
            self.maybe_compact()
            return
        if self.state.end_ask(ask.ask_id):
            self._llm_status = "ready"
            self._ask_task = None
            await self.finish_ask(ask, "complete")
            self.maybe_compact()

    async def finish_ask(self, ask: _Ask, reason: str) -> None:
        ask.reason = reason
        if self._recording is not None:
            self._recording.questions.append(
                Question(
                    ask_id=ask.ask_id,
                    question=ask.question,
                    answer=ask.text,
                    reason=reason,
                    at=ask.at,
                    tokens=ask.tokens,
                    ttft_ms=ask.ttft_ms,
                )
            )
            await self.checkpoint()
        await self.broadcast(
            p.ask_end(
                ask.ask_id, reason,  # type: ignore[arg-type]
                tokens=ask.tokens, ttft_ms=ask.ttft_ms,
            )
        )

    async def cancel_ask(self, ask_id: str | None = None) -> None:
        """Stop the answer being written. Same shape as ``cancel_hint``."""
        task = self._ask_task
        active = self.state.active_ask
        if ask_id is not None and ask_id != active:
            return
        self._ask_task = None
        if task is None:
            return
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        if active is None or not self.state.end_ask(active):
            return
        ask = next((a for a in self._asks if a.ask_id == active), None)
        if ask is not None:
            # Kept, as far as it got: it was asked for on purpose.
            await self.finish_ask(ask, "cancelled")

    # -- compaction ----------------------------------------------------------- #

    def maybe_compact(self) -> None:
        """Start summarizing the oldest part of the call, if it is due and the
        model is idle.

        Idle means no hint and no question in flight. The model server has
        one slot: a summary that ran alongside a hint would make the hint wait.
        So a summary only starts when nothing else is running, and anything
        that needs the model cancels it (``cancel_compaction``); it is cut
        again and retried at the next idle moment. Called after every final,
        and after every hint, answer and summary ends.
        """
        if (
            self._compact_task is not None
            or not self.state.accepts_audio
            or self.state.active_hint is not None
            or self.state.active_ask is not None
            or self.helper() is None
            or self.clock() < self._compact_retry_at
        ):
            return
        job = self.memory.pending()
        if job is None:
            return
        self._compact_task = asyncio.create_task(self.run_compaction(job))

    async def run_compaction(self, job: Job) -> None:
        helper = self.helper()
        assert helper is not None
        request = SummaryRequest(
            language=self.state.language or "en",
            kind=job.kind,
            lines=job.lines,
            notes=job.notes,
        )
        parts: list[str] = []

        async def on_chunk(chunk: str, index: int) -> None:
            del index
            parts.append(chunk)

        await self.broadcast(self.context_event())
        try:
            await consume(
                helper.summarize(request),
                first_token_s=self.summary_deadline_s,
                total_s=self.summary_deadline_s,
                started=time.perf_counter(),
                on_chunk=on_chunk,
                what="summary",
            )
            text = "".join(parts)
            if not text.strip():
                raise ValueError("the model finished without any content")
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - retried, reported once
            self._compact_task = None
            self._compact_retry_at = self.clock() + self.compact_retry_s
            log.warning("summarizing the conversation failed: %s", exc)
            if not self._compact_failure_reported:
                self._compact_failure_reported = True
                await self.broadcast(
                    p.error(
                        "compact_failed",
                        f"could not summarize the earlier conversation: {exc}. "
                        f"Questions still work; they will see less of the "
                        f"call until it does.",
                    )
                )
            await self.broadcast(self.context_event())
            return
        self._compact_task = None
        if self.memory.apply(job, text):
            self._compact_failure_reported = False
            log.info(
                "compacted %s: %d notes, %d literal lines",
                job.kind, len(self.memory.notes), len(self.memory.literal),
            )
            if self._recording is not None:
                self._recording.notes = [
                    ContextNote(text=n.text, first=n.first, end=n.end, level=n.level)
                    for n in self.memory.notes
                ]
                await self.checkpoint()
        await self.broadcast(self.context_event())
        self.maybe_compact()

    async def cancel_compaction(self) -> None:
        task, self._compact_task = self._compact_task, None
        if task is None:
            return
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        await self.broadcast(self.context_event())


class AskUnavailable(Exception):
    code = "ask_unavailable"


class ModelsRefused(Exception):
    """A model change the configuration or the request does not allow."""

    code = "bad_request"


#: Seconds to resolve a model server's name before calling it remote.
LOCALITY_TIMEOUT_S = 3.0


def _model_keys(section: dict[str, Any]) -> dict[str, Any]:
    """The part of ``[llm]`` that decides which model answers: not the memory
    sizes or the context declared for the profile budget."""
    from core.models_config import ASSISTANT_SLOT_KEYS

    return {k: v for k, v in section.items() if k in ASSISTANT_SLOT_KEYS}


async def _close_backend(backend: Any) -> None:
    """Release what a replaced backend holds (an HTTP client), if anything."""
    try:
        if hasattr(backend, "aclose"):
            await backend.aclose()
        elif hasattr(backend, "close"):
            backend.close()
    except Exception:  # noqa: BLE001 - it is being dropped either way
        log.debug("closing a replaced backend failed", exc_info=True)


class RecordingRefused(Exception):
    """The console asked to record in a way the configuration or the session
    does not allow."""

    code = "bad_request"


def serve_console(root: Path, request: Request) -> Response | None:
    """Answer a plain HTTP request with a console file.

    Returning ``None`` lets the request continue as a WebSocket handshake, which
    is how both protocols share one port.
    """
    if request.headers.get("Upgrade", "").lower() == "websocket":
        return None

    route = urlparse(request.path).path
    relative = "index.html" if route in ("/", "") else route.lstrip("/")
    target = (root / relative).resolve()
    if not target.is_relative_to(root.resolve()) or not target.is_file():
        return Response(404, "Not Found", Headers({"Content-Length": "0"}), b"")

    body = target.read_bytes()
    content_type = CONTENT_TYPES.get(target.suffix, "application/octet-stream")
    return Response(
        200,
        "OK",
        Headers(
            {
                "Content-Type": content_type,
                "Content-Length": str(len(body)),
                # The console is served from the operator's own machine and
                # changes whenever the core is updated. Caching it only makes a
                # stale UI harder to notice.
                "Cache-Control": "no-store",
            }
        ),
        body,
    )


#: ``/sessions/<session_id>/audio.wav``: a recorded session's audio.
AUDIO_ROUTE = re.compile(r"^/sessions/([^/]+)/audio\.wav$")

#: Most bytes one audio response carries. The HTTP side of the websockets
#: library sends a body whole, so an hour of audio (hundreds of MB) is served
#: in ranges; browsers ask for the next one by themselves.
AUDIO_CHUNK_BYTES = 1024 * 1024

_RANGE = re.compile(r"^bytes=(\d*)-(\d*)$")


def _empty(status: int, reason: str, extra: dict[str, str] | None = None) -> Response:
    headers = {"Content-Length": "0", "Cache-Control": "no-store"} | (extra or {})
    return Response(status, reason, Headers(headers), b"")


async def serve_session_audio(core: Core, request: Request) -> Response:
    """A recorded session's audio, both lanes as one stereo WAV, by range.

    Left channel the mic lane, right the far lane, composed from the two
    files on each request (``core.session.audio.stereo_range``), so a browser
    plays and seeks a session through one ``<audio>`` element. The token is
    required as on the WebSocket endpoints: this is a recording of people.

    Always answers ``206`` with at most ``AUDIO_CHUNK_BYTES``; a request with
    no ``Range`` is read as ``bytes=0-``. The query, which holds the token,
    is not logged.
    """
    match = AUDIO_ROUTE.match(urlparse(request.path).path)
    if match is None:
        return _empty(404, "Not Found")
    if not core.authorized(request.path):
        return _empty(401, "Unauthorized")
    history = core.history
    if history is None or not history.writable:
        return _empty(404, "Not Found")
    try:
        directory = history.audio_dir(match.group(1))
    except HistoryError:
        return _empty(404, "Not Found")
    if not directory.is_dir():
        return _empty(404, "Not Found")
    total = await asyncio.to_thread(stereo_size, directory)
    if total <= HEADER_BYTES:
        return _empty(404, "Not Found")

    wanted = _RANGE.match(request.headers.get("Range", "bytes=0-").strip())
    unsatisfiable = _empty(416, "Range Not Satisfiable", {"Content-Range": f"bytes */{total}"})
    if wanted is None or wanted.groups() == ("", ""):
        return unsatisfiable
    first, last = wanted.groups()
    if first == "":
        # A suffix: the last N bytes.
        start, end = max(0, total - int(last)), total - 1
    else:
        start = int(first)
        end = int(last) if last else total - 1
    if start >= total or end < start:
        return unsatisfiable
    end = min(end, total - 1, start + AUDIO_CHUNK_BYTES - 1)
    body = await asyncio.to_thread(stereo_range, directory, start, end)
    return Response(
        206,
        "Partial Content",
        Headers(
            {
                "Content-Type": "audio/wav",
                "Content-Length": str(len(body)),
                "Content-Range": f"bytes {start}-{end}/{total}",
                "Accept-Ranges": "bytes",
                "Cache-Control": "no-store",
            }
        ),
        body,
    )


def make_router(core: Core):
    """Route a connection to the endpoint its path names.

    Exposed rather than nested inside `run` so the tests drive the same
    routing the server does. Three test modules had their own copy of this,
    which meant the real one was never executed by anything.
    """

    async def router(connection: ServerConnection) -> None:
        route = urlparse(connection.request.path).path
        if route == "/capture":
            await core.handle_capture(connection)
        elif route == "/console":
            await core.handle_console(connection)
        else:
            await connection.close(1003, "unknown endpoint")

    return router


def serve_core(
    core: Core, host: str, port: int, console_root: Path = CONSOLE_ROOT
):
    """The server as an async context manager, for `run` and for tests."""

    async def process_request(
        connection: ServerConnection, request: Request
    ) -> Response | None:
        del connection
        if request.headers.get("Upgrade", "").lower() == "websocket":
            return None
        if urlparse(request.path).path.startswith("/sessions/"):
            return await serve_session_audio(core, request)
        return serve_console(console_root, request)

    return serve(make_router(core), host, port, process_request=process_request)


async def run(
    core: Core, host: str, port: int, console_root: Path = CONSOLE_ROOT
) -> None:
    async with serve_core(core, host, port, console_root):
        log.info("listening on ws://%s:%d", host, port)
        if core.devices is not None:
            await core.devices.start()
        try:
            await asyncio.Future()
        finally:
            if core.devices is not None:
                await core.devices.close()


def load_config(path: Path | None) -> dict[str, Any]:
    if path is None:
        return {}
    import tomllib

    return tomllib.loads(path.read_text(encoding="utf-8"))
