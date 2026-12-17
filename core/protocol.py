"""Wire protocol for Susurro.

Two WebSocket endpoints, documented in `docs/architecture/protocol.md`:

* ``/capture`` — one connection per audio lane. A JSON hello, then binary audio
  frames.
* ``/console`` — bidirectional JSON. Transcript and hint events out, commands in.

This module is pure: it parses, validates and builds messages, and knows nothing
about sockets, sessions or models. That split exists so the protocol can be
tested exhaustively without standing anything up, and so a second capture client
can be written against a specification rather than against the server's
behaviour.

Validation is strict on purpose. Unknown fields and out-of-range values are
rejected rather than ignored, because the alternative is a capture client that
appears to work for an hour and then desynchronises in a way nobody can trace.
"""

from __future__ import annotations

import json
import struct
from dataclasses import dataclass
from typing import Any, Final, Literal

PROTOCOL_VERSION: Final = 1

Lane = Literal["mic", "far"]
Language = Literal["en", "es"]
Mode = Literal["conversational", "technical", "business"]
HintTrigger = Literal["manual", "speculative"]
HintEndReason = Literal["complete", "cancelled", "error"]
RecordLevel = Literal["off", "transcript", "audio"]

LANES: Final[frozenset[str]] = frozenset({"mic", "far"})
LANGUAGES: Final[frozenset[str]] = frozenset({"en", "es"})
MODES: Final[frozenset[str]] = frozenset({"conversational", "technical", "business"})
HINT_TRIGGERS: Final[frozenset[str]] = frozenset({"manual", "speculative"})
HINT_END_REASONS: Final[frozenset[str]] = frozenset({"complete", "cancelled", "error"})
#: What a session writes to disk: nothing, its transcript, or its transcript
#: and its audio. Ordered: each level includes the one before it.
RECORD_LEVELS: Final[tuple[str, ...]] = ("off", "transcript", "audio")

#: Longest question the console may type. A question is read by a person
#: sitting in a meeting; past this it is a paste, and a paste of that size would
#: crowd the conversation itself out of the model's context.
MAX_QUESTION_CHARS: Final = 2000

#: Highest loudspeaker ratio the console may set (see ``core.bleed``). Past it
#: the mic lane is silenced whenever the far lane talks, whatever the user says,
#: which is headphones' job, not a ratio's.
MAX_BLEED_RATIO: Final = 8.0

#: Longest note the console may add. A note is typed mid-call to remember one
#: thing; the cap is the question's, for the same reason.
MAX_NOTE_CHARS: Final = 2000

#: The model slots the console can configure, and the backends each accepts.
MODEL_SLOTS: Final[tuple[str, ...]] = ("stt", "llm", "assistant")
STT_BACKENDS: Final[frozenset[str]] = frozenset({"fake", "whisper", "whispercpp"})
LLM_BACKENDS: Final[frozenset[str]] = frozenset({"fake", "openai"})
#: Highest sampling temperature the console may set.
MAX_TEMPERATURE: Final = 2.0

#: The only audio format the core accepts. Both values are fixed rather than
#: negotiated: 16 kHz is what the speech models consume, and a 20 ms frame is
#: what the voice activity detector steps on.
CODEC: Final = "opus"
SAMPLE_RATE: Final = 16_000
FRAME_MS: Final = 20

#: Timestamp plus Opus packet. An Opus frame at this rate is a few hundred bytes;
#: the cap exists to make a desynchronised stream fail loudly and early.
TIMESTAMP_STRUCT: Final = struct.Struct("<Q")
TIMESTAMP_BYTES: Final = TIMESTAMP_STRUCT.size
MAX_PAYLOAD_BYTES: Final = 4_000
MAX_TIMESTAMP_US: Final = 2**64 - 1


class ProtocolError(Exception):
    """Base class for anything the peer did wrong.

    ``code`` is what travels back in an ``error`` event, so it is part of the
    protocol surface and should stay stable.
    """

    code = "protocol_error"


class UnsupportedVersion(ProtocolError):
    code = "unsupported_version"


class MalformedMessage(ProtocolError):
    code = "malformed_message"


class MalformedFrame(ProtocolError):
    code = "malformed_frame"


def _require_mapping(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise MalformedMessage(f"expected a JSON object, got {type(raw).__name__}")
    return raw


def _require(obj: dict[str, Any], key: str, kind: type | tuple[type, ...]) -> Any:
    if key not in obj:
        raise MalformedMessage(f"missing required field {key!r}")
    value = obj[key]
    # bool is a subclass of int; a boolean where a number belongs is a bug.
    if isinstance(value, bool) and kind is int:
        raise MalformedMessage(f"field {key!r} must be an int, got bool")
    if not isinstance(value, kind):
        raise MalformedMessage(f"field {key!r} has wrong type {type(value).__name__}")
    return value


def _require_choice(obj: dict[str, Any], key: str, allowed: frozenset[str]) -> str:
    value = _require(obj, key, str)
    if value not in allowed:
        raise MalformedMessage(
            f"field {key!r} must be one of {sorted(allowed)}, got {value!r}"
        )
    return value


def _reject_unknown(obj: dict[str, Any], known: frozenset[str], where: str) -> None:
    unknown = set(obj) - known
    if unknown:
        raise MalformedMessage(f"unknown field(s) in {where}: {sorted(unknown)}")


# --------------------------------------------------------------------------- #
# Capture endpoint
# --------------------------------------------------------------------------- #

_HELLO_FIELDS: Final = frozenset(
    {"type", "protocol", "session_id", "lane", "codec", "sample_rate", "frame_ms", "client"}
)


@dataclass(frozen=True, slots=True)
class Hello:
    """First message on a ``/capture`` connection. Establishes the lane."""

    session_id: str
    lane: Lane
    client: str
    protocol: int = PROTOCOL_VERSION
    codec: str = CODEC
    sample_rate: int = SAMPLE_RATE
    frame_ms: int = FRAME_MS

    def to_json(self) -> str:
        return json.dumps(
            {
                "type": "hello",
                "protocol": self.protocol,
                "session_id": self.session_id,
                "lane": self.lane,
                "codec": self.codec,
                "sample_rate": self.sample_rate,
                "frame_ms": self.frame_ms,
                "client": self.client,
            }
        )

    @classmethod
    def from_json(cls, raw: str | bytes) -> Hello:
        try:
            obj = _require_mapping(json.loads(raw))
        except json.JSONDecodeError as exc:
            raise MalformedMessage(f"invalid JSON: {exc.msg}") from exc

        if _require(obj, "type", str) != "hello":
            raise MalformedMessage("first capture message must be a hello")

        # Version is checked before anything else about the body, unknown fields
        # included: a future version may legitimately carry fields this parser
        # would reject, and "your client is too new" is a far more useful error
        # than a complaint about an unknown field.
        version = _require(obj, "protocol", int)
        if version != PROTOCOL_VERSION:
            raise UnsupportedVersion(
                f"protocol version {version} is not supported; core speaks {PROTOCOL_VERSION}"
            )

        _reject_unknown(obj, _HELLO_FIELDS, "hello")

        session_id = _require(obj, "session_id", str)
        if not session_id:
            raise MalformedMessage("session_id must not be empty")

        lane = _require_choice(obj, "lane", LANES)

        codec = _require(obj, "codec", str)
        if codec != CODEC:
            raise MalformedMessage(f"codec must be {CODEC!r}, got {codec!r}")

        sample_rate = _require(obj, "sample_rate", int)
        if sample_rate != SAMPLE_RATE:
            raise MalformedMessage(f"sample_rate must be {SAMPLE_RATE}, got {sample_rate}")

        frame_ms = _require(obj, "frame_ms", int)
        if frame_ms != FRAME_MS:
            raise MalformedMessage(f"frame_ms must be {FRAME_MS}, got {frame_ms}")

        client = _require(obj, "client", str)
        if not client:
            raise MalformedMessage("client must not be empty")

        return cls(
            session_id=session_id,
            lane=lane,  # type: ignore[arg-type]
            client=client,
            protocol=version,
            codec=codec,
            sample_rate=sample_rate,
            frame_ms=frame_ms,
        )


@dataclass(frozen=True, slots=True)
class AudioFrame:
    """One 20 ms Opus packet, stamped by the client's monotonic clock.

    The timestamp is the client's, not the core's. The core uses it to order
    packets within a lane and to measure jitter; it never assumes two clients
    agree on a clock. See the open question in
    ``docs/architecture/protocol.md``.
    """

    timestamp_us: int
    payload: bytes

    def __post_init__(self) -> None:
        if self.timestamp_us < 0 or self.timestamp_us > MAX_TIMESTAMP_US:
            raise MalformedFrame(f"timestamp {self.timestamp_us} out of range")
        if not self.payload:
            raise MalformedFrame("empty payload")
        if len(self.payload) > MAX_PAYLOAD_BYTES:
            raise MalformedFrame(
                f"payload is {len(self.payload)} bytes, over the {MAX_PAYLOAD_BYTES} cap"
            )

    def encode(self) -> bytes:
        return TIMESTAMP_STRUCT.pack(self.timestamp_us) + self.payload

    @classmethod
    def decode(cls, data: bytes) -> AudioFrame:
        if len(data) <= TIMESTAMP_BYTES:
            raise MalformedFrame(
                f"frame is {len(data)} bytes, needs more than {TIMESTAMP_BYTES}"
            )
        (timestamp_us,) = TIMESTAMP_STRUCT.unpack_from(data)
        return cls(timestamp_us=timestamp_us, payload=bytes(data[TIMESTAMP_BYTES:]))


def ready() -> str:
    """Core's answer to a hello it accepted."""
    return json.dumps({"type": "ready", "protocol": PROTOCOL_VERSION})


# --------------------------------------------------------------------------- #
# Console endpoint — events out
# --------------------------------------------------------------------------- #


def transcript_partial(lane: Lane, text: str, t: float) -> str:
    """Current best guess for an open segment. Replaced on every pass.

    Partials never reach the language model: the prompt is append-only, and
    rewriting earlier tokens would invalidate the prefix cache.
    """
    _check_lane(lane)
    return json.dumps({"type": "transcript.partial", "lane": lane, "text": text, "t": t})


def transcript_final(lane: Lane, text: str, t: float, dur: float, seq: int) -> str:
    """Committed text for a closed segment. Never revised."""
    _check_lane(lane)
    if seq < 0:
        raise MalformedMessage(f"seq must not be negative, got {seq}")
    if dur < 0:
        raise MalformedMessage(f"dur must not be negative, got {dur}")
    return json.dumps(
        {
            "type": "transcript.final",
            "lane": lane,
            "text": text,
            "t": t,
            "dur": dur,
            "seq": seq,
        }
    )


def hint_start(hint_id: str, trigger: HintTrigger, mode: Mode) -> str:
    if trigger not in HINT_TRIGGERS:
        raise MalformedMessage(f"unknown hint trigger {trigger!r}")
    if mode not in MODES:
        raise MalformedMessage(f"unknown mode {mode!r}")
    return json.dumps(
        {"type": "hint.start", "hint_id": hint_id, "trigger": trigger, "mode": mode}
    )


def hint_delta(hint_id: str, text: str) -> str:
    return json.dumps({"type": "hint.delta", "hint_id": hint_id, "text": text})


def hint_end(
    hint_id: str,
    reason: HintEndReason,
    *,
    tokens: int | None = None,
    ttft_ms: int | None = None,
) -> str:
    """End of a hint.

    ``reason="cancelled"`` is the normal outcome of a speculative generation the
    other party interrupted, not an error. The console discards the partial hint
    instead of showing it.
    """
    if reason not in HINT_END_REASONS:
        raise MalformedMessage(f"unknown hint end reason {reason!r}")
    event: dict[str, Any] = {"type": "hint.end", "hint_id": hint_id, "reason": reason}
    if tokens is not None:
        event["tokens"] = tokens
    if ttft_ms is not None:
        event["ttft_ms"] = ttft_ms
    return json.dumps(event)


def ask_start(ask_id: str, question: str) -> str:
    """A typed question has been accepted and its answer is being written.

    The question is echoed so every console shows the same thread, including
    one that did not type it.
    """
    return json.dumps({"type": "ask.start", "ask_id": ask_id, "question": question})


def ask_delta(ask_id: str, text: str) -> str:
    return json.dumps({"type": "ask.delta", "ask_id": ask_id, "text": text})


def ask_end(
    ask_id: str,
    reason: HintEndReason,
    *,
    tokens: int | None = None,
    ttft_ms: int | None = None,
) -> str:
    """End of an answer. Same reasons as a hint.

    Unlike a hint, a cancelled answer stays on screen as far as it got: it was
    asked for on purpose, and the person may still want the half they have.
    """
    if reason not in HINT_END_REASONS:
        raise MalformedMessage(f"unknown ask end reason {reason!r}")
    event: dict[str, Any] = {"type": "ask.end", "ask_id": ask_id, "reason": reason}
    if tokens is not None:
        event["tokens"] = tokens
    if ttft_ms is not None:
        event["ttft_ms"] = ttft_ms
    return json.dumps(event)


def note(note_id: str, text: str, t: float) -> str:
    """A note the user added, at ``t`` seconds on the session timeline: the
    clock transcript lines are stamped with, so it sorts among them."""
    return json.dumps({"type": "note", "note_id": note_id, "text": text, "t": t})


def models(
    *,
    editable: bool,
    overlay: str,
    stt: dict[str, Any],
    llm: dict[str, Any],
    assistant: dict[str, Any] | None,
    context_tokens: int,
    profile_budget_chars: int | None,
) -> str:
    """The models the core uses, for the console's Models screen.

    ``overlay`` is ``none`` (nothing saved from the console), ``active`` or
    ``off`` (the console's changes last until restart). Each slot says where
    its values come from (``source``) and whether its server is on this
    machine's networks (``locality``). An API key is never sent: only
    ``api_key_set``. ``assistant`` is null when the hint model answers
    questions too.
    """
    if overlay not in {"none", "active", "off"}:
        raise MalformedMessage(f"unknown overlay state {overlay!r}")
    for slot in (stt, llm, assistant):
        if slot is not None and "api_key" in slot:
            raise MalformedMessage("an API key must never leave the core")
    return json.dumps(
        {
            "type": "models", "editable": editable, "overlay": overlay,
            "context_tokens": context_tokens,
            "profile_budget_chars": profile_budget_chars,
            "stt": stt, "llm": llm, "assistant": assistant,
        }
    )


def models_check(results: list[dict[str, Any]]) -> str:
    """What testing each model found: ``ok``, ``warn`` or ``fail`` per slot.

    The answer to ``models.check``, named apart from it so that a message's
    type alone says which way it goes.
    """
    for result in results:
        if result.get("status") not in {"ok", "warn", "fail"}:
            raise MalformedMessage(f"unknown check status {result.get('status')!r}")
    return json.dumps({"type": "models.checked", "results": results})


def notes(items: list[tuple[str, str, float]]) -> str:
    """Every note the core still holds, as ``(note_id, text, t)``.

    Sent to a console that connects while no session is live (the notes of the
    last one are kept until the next Start) and, emptied, to every console after
    ``notes.clear``. During a live session notes go out one at a time as
    ``note``.
    """
    return json.dumps(
        {
            "type": "notes",
            "notes": [{"note_id": i, "text": text, "t": t} for i, text, t in items],
        }
    )


def context(notes: int, literal_lines: int, compacting: bool, omitted: bool) -> str:
    """What a question would be given right now.

    ``notes`` summarize the oldest part of the conversation; ``literal_lines``
    are carried word for word. ``omitted`` means summarizing has fallen behind
    and the oldest unsummarized lines are being left out of questions. Shown in
    the console, because an answer from a summary is less reliable than one
    from the words, and the reader should know which they are getting.
    """
    if notes < 0 or literal_lines < 0:
        raise MalformedMessage("context counts must not be negative")
    return json.dumps(
        {
            "type": "context",
            "notes": notes,
            "literal_lines": literal_lines,
            "compacting": compacting,
            "omitted": omitted,
        }
    )


def profiles(entries: list[dict[str, Any]], *, budget_chars: int | None = None) -> str:
    """The profiles the core can load.

    Sent on request and after ``session.config`` fails to find one. Without it
    a console has to be told profile ids out of band, which in practice meant
    hand-editing a URL.

    Each entry may carry ``chars``, the length of the profile's preamble: what
    is prefilled into the model before the conversation. ``budget_chars`` is
    how much of the declared context a profile may use before long calls lose
    room (an estimate, see ``Core.profile_budget_chars``); omitted when the
    core was not told the context size.
    """
    for entry in entries:
        missing = {"id", "label", "language", "mode"} - set(entry)
        if missing:
            raise MalformedMessage(f"profile entry missing {sorted(missing)}")
    event: dict[str, Any] = {"type": "profiles", "profiles": entries}
    if budget_chars is not None:
        event["budget_chars"] = budget_chars
    return json.dumps(event)


def preamble(text: str) -> str:
    """What a profile draft would prefill into the model, exactly."""
    return json.dumps({"type": "preamble", "chars": len(text), "text": text})


def profile(entry: dict[str, Any]) -> str:
    """One profile in full, including its context, for the editor."""
    return json.dumps({"type": "profile", "profile": entry})


def sessions(
    entries: list[dict[str, Any]],
    recording: bool,
    *,
    record_default: str = "off",
    record_from_console: bool = False,
    disk: dict[str, int] | None = None,
) -> str:
    """Recorded sessions, newest first.

    ``recording`` says whether the configuration records sessions unless the
    console says otherwise. ``record`` says what a session records unless the
    console chooses, and whether it may choose. What the live session is
    actually writing is in ``state``; the console shows that, because a tool
    that quietly records conversations is not one anybody should trust.
    """
    if record_default not in RECORD_LEVELS:
        raise MalformedMessage(f"unknown record level {record_default!r}")
    return json.dumps(
        {
            "type": "sessions",
            "recording": recording,
            "record": {"default": record_default, "from_console": record_from_console},
            "disk": disk or {"used_bytes": 0, "free_bytes": 0},
            "sessions": entries,
        }
    )


def session(recording: dict[str, Any]) -> str:
    """One recorded session in full, for the review screen.

    ``recording`` is ``Recording.to_dict()``: lines, hints, questions, the
    notes the assistant summarized the call into, the notes the user typed,
    and ``audio`` (where on the session clock the audio starts and ends, or
    ``None``). Times are on the session clock, which is also the audio's.
    """
    return json.dumps({"type": "session", "session": recording})


def export(session_id: str, markdown: str) -> str:
    return json.dumps(
        {"type": "export", "session_id": session_id, "markdown": markdown}
    )


def state(
    session: str,
    stt: str,
    llm: str,
    lanes: dict[str, str],
    bleed_ratio: float = 0.0,
    hints_auto: bool = True,
    recording: str = "off",
) -> str:
    """The session as it stands. ``recording`` is what it is writing to disk
    right now: ``off``, ``transcript``, or ``audio`` (transcript and audio)."""
    unknown = set(lanes) - LANES
    if unknown:
        raise MalformedMessage(f"unknown lane(s) {sorted(unknown)}")
    if recording not in RECORD_LEVELS:
        raise MalformedMessage(f"unknown record level {recording!r}")
    return json.dumps(
        {
            "type": "state", "session": session, "stt": stt, "llm": llm,
            "lanes": lanes, "bleed_ratio": bleed_ratio, "hints_auto": hints_auto,
            "recording": recording,
        }
    )


def devices(
    sources: list[dict[str, Any]],
    lanes: dict[str, dict[str, Any]],
    recommended: dict[str, dict[str, Any]],
    probe: dict[str, Any] | None = None,
) -> str:
    """The audio sources the core can capture, and what each lane uses.

    Sent when a console connects, when it opens the device panel, and whenever
    a selection, a source's health or the device list changes. Only sent by a
    core that captures devices itself (see ``core.devices``).

    ``probe`` is the last speech probe: ``None`` before any,
    ``{"state": "listening", "seconds": s}``, ``{"state": "heard", "source":
    name}`` or ``{"state": "silent"}``.
    """
    unknown = (set(lanes) | set(recommended)) - LANES
    if unknown:
        raise MalformedMessage(f"unknown lane(s) {sorted(unknown)}")
    return json.dumps(
        {
            "type": "devices", "sources": sources, "lanes": lanes,
            "recommended": recommended, "probe": probe,
        }
    )


def levels(entries: dict[str, dict[str, Any]]) -> str:
    """Peak and RMS in dBFS per metered source, ten times a second."""
    return json.dumps({"type": "levels", "levels": entries})


def error(code: str, detail: str) -> str:
    return json.dumps({"type": "error", "code": code, "detail": detail})


def error_for(exc: ProtocolError) -> str:
    return error(exc.code, str(exc))


def _check_lane(lane: str) -> None:
    if lane not in LANES:
        raise MalformedMessage(f"unknown lane {lane!r}")


# --------------------------------------------------------------------------- #
# Console endpoint — commands in
# --------------------------------------------------------------------------- #


@dataclass(frozen=True, slots=True)
class HintRequest:
    mode: Mode


@dataclass(frozen=True, slots=True)
class HintCancel:
    hint_id: str


@dataclass(frozen=True, slots=True)
class AskRequest:
    """A question typed into the console, about the conversation so far."""

    question: str


@dataclass(frozen=True, slots=True)
class AskCancel:
    ask_id: str


@dataclass(frozen=True, slots=True)
class BleedSet:
    """A new loudspeaker ratio for the mic lane, from the person in the call.

    They are the only one who can see the far voice turning up in their own
    lane, and the right value depends on where the speakers are. 0 turns the
    rule off.
    """

    ratio: float


@dataclass(frozen=True, slots=True)
class HintsAuto:
    """Whether a hint starts by itself when the other party stops talking.

    Off, the far lane's end of turn no longer writes a hint; the hint key and
    questions still work, because those are asked for. Settable mid-call: a
    stream of suggestions nobody wants is noticed once the call has started.
    """

    enabled: bool


@dataclass(frozen=True, slots=True)
class NoteAdd:
    """Something the user typed to remember, stamped on the session timeline."""

    text: str


@dataclass(frozen=True, slots=True)
class NotesClear:
    """Forget the notes kept from the last session. Refused while one is live."""


@dataclass(frozen=True, slots=True)
class DevicesOpen:
    """The console shows its device panel: meter every source until closed."""


@dataclass(frozen=True, slots=True)
class DevicesClose:
    pass


@dataclass(frozen=True, slots=True)
class DevicesSelect:
    """Capture a lane from a source, mid-call included.

    ``source`` is a source name from the ``devices`` event, ``"auto"`` (far
    lane only: the monitor of the sink the call plays through, followed when
    it moves), or ``None`` to stop capturing that lane here.
    """

    lane: Lane
    source: str | None


@dataclass(frozen=True, slots=True)
class DevicesProbe:
    """Listen to every input for a few seconds while the user speaks.

    The input whose level rises is recommended for the lane, with the reason
    ``speech``. Microphone lane only: the far lane follows the call by itself.
    """

    lane: Lane


@dataclass(frozen=True, slots=True)
class SessionConfig:
    """Static context for a session.

    Must arrive before :class:`SessionStart`: it decides the preamble that gets
    prefilled into the prompt cache, and the recognizer that gets loaded. The
    server rejects it mid-session rather than honouring it silently.
    """

    profile_id: str
    language: Language
    mode: Mode
    #: What this session writes to disk. ``None`` leaves it to the
    #: configuration (``[session] record`` and ``record_audio``).
    record: RecordLevel | None = None


@dataclass(frozen=True, slots=True)
class RecordingSet:
    """Change what the live session writes to disk, without stopping it.

    Lowering is always allowed: if the other party asks not to be recorded,
    that has to be possible mid-call, and stopping the session would cost the
    prompt cache. Raising from ``transcript`` to ``audio`` is allowed once.
    """

    level: RecordLevel


@dataclass(frozen=True, slots=True)
class SessionDeleteAudio:
    """Remove a recorded session's audio and keep its transcript."""

    session_id: str


@dataclass(frozen=True, slots=True)
class ProfilesRequest:
    pass


@dataclass(frozen=True, slots=True)
class SessionsRequest:
    pass


@dataclass(frozen=True, slots=True)
class SessionExport:
    session_id: str


@dataclass(frozen=True, slots=True)
class SessionLoad:
    """Ask for one recorded session in full, to review it."""

    session_id: str


@dataclass(frozen=True, slots=True)
class SessionDelete:
    """Remove a recording. Deleting has to be as easy as recording."""

    session_id: str


@dataclass(frozen=True, slots=True)
class ProfileRequest:
    """Ask for one profile in full, context included."""

    profile_id: str


@dataclass(frozen=True, slots=True)
class ProfileDelete:
    """Remove a profile's file."""

    profile_id: str


@dataclass(frozen=True, slots=True)
class ProfilePreview:
    """Ask what a draft context would prefill into the model, without saving it."""

    context: dict[str, str]


@dataclass(frozen=True, slots=True)
class ProfileSave:
    """Write a profile. Creates it if the id is new.

    The console is the only writer, and it is reachable by anyone holding the
    token, so this is the message that turns the token from a read credential
    into a write one. See the network note in the architecture overview.
    """

    profile_id: str
    label: str
    language: Language
    mode: Mode
    context: dict[str, str]


@dataclass(frozen=True, slots=True)
class SessionStart:
    pass


@dataclass(frozen=True, slots=True)
class SessionStop:
    pass


@dataclass(frozen=True, slots=True)
class ModelsRequest:
    pass


@dataclass(frozen=True, slots=True)
class ModelsSave:
    """Point the core at other models. Refused during a live session.

    ``assistant`` None means the hint model answers questions too. An endpoint
    off this machine's networks needs ``confirm_remote``: it would receive the
    transcript and the profile.
    """

    stt: dict[str, Any]
    llm: dict[str, Any]
    assistant: dict[str, Any] | None
    confirm_remote: bool = False


@dataclass(frozen=True, slots=True)
class ModelsReset:
    """Forget what the console saved and go back to the configuration file."""


@dataclass(frozen=True, slots=True)
class ModelsCheck:
    """Test the models, or a draft of them, in the background.

    A slot missing from ``draft`` is tested as configured. A draft
    ``assistant`` of None reports that the hint model answers.
    """

    draft: dict[str, dict[str, Any] | None]


ConsoleCommand = (
    ModelsRequest
    | ModelsSave
    | ModelsReset
    | ModelsCheck
    | HintRequest
    | HintCancel
    | AskRequest
    | AskCancel
    | BleedSet
    | HintsAuto
    | NoteAdd
    | NotesClear
    | DevicesOpen
    | DevicesClose
    | DevicesSelect
    | DevicesProbe
    | SessionConfig
    | SessionStart
    | SessionStop
    | ProfilesRequest
    | ProfileRequest
    | ProfileSave
    | ProfileDelete
    | ProfilePreview
    | SessionsRequest
    | SessionExport
    | SessionLoad
    | SessionDelete
    | SessionDeleteAudio
    | RecordingSet
)

#: The sections a profile's context may carry. Mirrors
#: ``core.session.profiles.CONTEXT_SECTIONS``; kept here so the protocol can
#: reject an unknown section without importing the session layer.
CONTEXT_SECTIONS: Final[frozenset[str]] = frozenset({"resume", "role", "notes"})

_COMMAND_FIELDS: Final[dict[str, frozenset[str]]] = {
    "hint.request": frozenset({"type", "mode"}),
    "hint.cancel": frozenset({"type", "hint_id"}),
    "ask.request": frozenset({"type", "question"}),
    "ask.cancel": frozenset({"type", "ask_id"}),
    "bleed.set": frozenset({"type", "ratio"}),
    "hints.auto": frozenset({"type", "enabled"}),
    "note.add": frozenset({"type", "text"}),
    "notes.clear": frozenset({"type"}),
    "devices.open": frozenset({"type"}),
    "devices.close": frozenset({"type"}),
    "devices.select": frozenset({"type", "lane", "source"}),
    "devices.probe": frozenset({"type", "lane"}),
    "session.config": frozenset({"type", "profile_id", "language", "mode", "record"}),
    "recording.set": frozenset({"type", "level"}),
    "session.delete_audio": frozenset({"type", "session_id"}),
    "session.start": frozenset({"type"}),
    "session.stop": frozenset({"type"}),
    "profiles.request": frozenset({"type"}),
    "sessions.request": frozenset({"type"}),
    "session.export": frozenset({"type", "session_id"}),
    "session.load": frozenset({"type", "session_id"}),
    "session.delete": frozenset({"type", "session_id"}),
    "profile.request": frozenset({"type", "profile_id"}),
    "profile.save": frozenset(
        {"type", "profile_id", "label", "language", "mode", "context"}
    ),
    "profile.delete": frozenset({"type", "profile_id"}),
    "profile.preview": frozenset({"type", "context"}),
    "models.request": frozenset({"type"}),
    "models.save": frozenset({"type", "stt", "llm", "assistant", "confirm_remote"}),
    "models.reset": frozenset({"type"}),
    "models.check": frozenset({"type", "draft"}),
}


def parse_console_command(raw: str | bytes) -> ConsoleCommand:
    try:
        obj = _require_mapping(json.loads(raw))
    except json.JSONDecodeError as exc:
        raise MalformedMessage(f"invalid JSON: {exc.msg}") from exc

    kind = _require(obj, "type", str)
    if kind not in _COMMAND_FIELDS:
        raise MalformedMessage(f"unknown console command {kind!r}")
    _reject_unknown(obj, _COMMAND_FIELDS[kind], kind)

    if kind == "hint.request":
        return HintRequest(mode=_require_choice(obj, "mode", MODES))  # type: ignore[arg-type]
    if kind == "hint.cancel":
        hint_id = _require(obj, "hint_id", str)
        if not hint_id:
            raise MalformedMessage("hint_id must not be empty")
        return HintCancel(hint_id=hint_id)
    if kind == "ask.request":
        question = _require(obj, "question", str).strip()
        if not question:
            raise MalformedMessage("question must not be blank")
        if len(question) > MAX_QUESTION_CHARS:
            raise MalformedMessage(
                f"question is {len(question)} characters; at most "
                f"{MAX_QUESTION_CHARS} are accepted"
            )
        return AskRequest(question=question)
    if kind == "ask.cancel":
        ask_id = _require(obj, "ask_id", str)
        if not ask_id:
            raise MalformedMessage("ask_id must not be empty")
        return AskCancel(ask_id=ask_id)
    if kind == "bleed.set":
        ratio = obj.get("ratio")
        # bool is an int in Python; true must not read as a ratio of 1.
        if isinstance(ratio, bool) or not isinstance(ratio, (int, float)):
            raise MalformedMessage("ratio must be a number")
        if not 0 <= ratio <= MAX_BLEED_RATIO:
            raise MalformedMessage(f"ratio must be between 0 and {MAX_BLEED_RATIO:g}")
        return BleedSet(ratio=float(ratio))
    if kind == "hints.auto":
        return HintsAuto(enabled=_require(obj, "enabled", bool))
    if kind == "note.add":
        text = _require(obj, "text", str).strip()
        if not text:
            raise MalformedMessage("note must not be blank")
        if len(text) > MAX_NOTE_CHARS:
            raise MalformedMessage(
                f"note is {len(text)} characters; at most {MAX_NOTE_CHARS} are accepted"
            )
        return NoteAdd(text=text)
    if kind == "notes.clear":
        return NotesClear()
    if kind == "devices.open":
        return DevicesOpen()
    if kind == "devices.close":
        return DevicesClose()
    if kind == "devices.select":
        lane = _require_choice(obj, "lane", LANES)
        if "source" not in obj:
            raise MalformedMessage("missing required field 'source'")
        source = obj["source"]
        if source is not None and (not isinstance(source, str) or not source.strip()):
            raise MalformedMessage("source must be a source name, \"auto\" or null")
        if source == "auto" and lane != "far":
            raise MalformedMessage("only the far lane can be \"auto\"")
        return DevicesSelect(lane=lane, source=source)  # type: ignore[arg-type]
    if kind == "devices.probe":
        lane = _require_choice(obj, "lane", LANES)
        if lane != "mic":
            raise MalformedMessage("only the mic lane can be probed")
        return DevicesProbe(lane=lane)  # type: ignore[arg-type]
    if kind == "session.config":
        profile_id = _require(obj, "profile_id", str)
        if not profile_id:
            raise MalformedMessage("profile_id must not be empty")
        return SessionConfig(
            profile_id=profile_id,
            language=_require_choice(obj, "language", LANGUAGES),  # type: ignore[arg-type]
            mode=_require_choice(obj, "mode", MODES),  # type: ignore[arg-type]
            record=(
                _require_choice(obj, "record", frozenset(RECORD_LEVELS))  # type: ignore[arg-type]
                if "record" in obj
                else None
            ),
        )
    if kind == "recording.set":
        return RecordingSet(
            level=_require_choice(obj, "level", frozenset(RECORD_LEVELS))  # type: ignore[arg-type]
        )
    if kind == "session.delete_audio":
        return SessionDeleteAudio(session_id=_require_identifier(obj, "session_id"))
    if kind == "session.start":
        return SessionStart()
    if kind == "profiles.request":
        return ProfilesRequest()
    if kind == "sessions.request":
        return SessionsRequest()
    if kind == "session.export":
        return SessionExport(session_id=_require_identifier(obj, "session_id"))
    if kind == "session.load":
        return SessionLoad(session_id=_require_identifier(obj, "session_id"))
    if kind == "session.delete":
        return SessionDelete(session_id=_require_identifier(obj, "session_id"))
    if kind == "profile.request":
        return ProfileRequest(profile_id=_require_identifier(obj, "profile_id"))
    if kind == "profile.delete":
        return ProfileDelete(profile_id=_require_identifier(obj, "profile_id"))
    if kind == "profile.preview":
        return ProfilePreview(context=_require_context(obj))
    if kind == "models.request":
        return ModelsRequest()
    if kind == "models.reset":
        return ModelsReset()
    if kind == "models.save":
        if "assistant" not in obj:
            raise MalformedMessage("missing required field 'assistant' (null for the hint model)")
        confirm = obj.get("confirm_remote", False)
        if not isinstance(confirm, bool):
            raise MalformedMessage("confirm_remote must be a boolean")
        return ModelsSave(
            stt=parse_model_slot("stt", _require(obj, "stt", dict)),
            llm=parse_model_slot("llm", _require(obj, "llm", dict)),
            assistant=(
                None if obj["assistant"] is None
                else parse_model_slot("assistant", _require(obj, "assistant", dict))
            ),
            confirm_remote=confirm,
        )
    if kind == "models.check":
        raw = obj.get("draft", {})
        if not isinstance(raw, dict):
            raise MalformedMessage("draft must be an object")
        _reject_unknown(raw, frozenset(MODEL_SLOTS), "models.check draft")
        draft: dict[str, dict[str, Any] | None] = {}
        for slot, value in raw.items():
            if value is None and slot == "assistant":
                draft[slot] = None
            elif isinstance(value, dict):
                draft[slot] = parse_model_slot(slot, value)
            else:
                raise MalformedMessage(f"draft.{slot} must be an object")
        return ModelsCheck(draft=draft)
    if kind == "profile.save":
        context = _require_context(obj)
        label = _require(obj, "label", str)
        if not label.strip():
            raise MalformedMessage("label must not be blank")
        return ProfileSave(
            profile_id=_require_identifier(obj, "profile_id"),
            label=label,
            language=_require_choice(obj, "language", LANGUAGES),  # type: ignore[arg-type]
            mode=_require_choice(obj, "mode", MODES),  # type: ignore[arg-type]
            context=dict(context),
        )
    return SessionStop()


def _require_context(obj: dict[str, Any]) -> dict[str, str]:
    """A profile's context object: known sections only, each a string."""
    context = _require(obj, "context", dict)
    unknown = set(context) - CONTEXT_SECTIONS
    if unknown:
        raise MalformedMessage(
            f"unknown context section(s) {sorted(unknown)}; "
            f"expected {sorted(CONTEXT_SECTIONS)}"
        )
    for key, value in context.items():
        if not isinstance(value, str):
            raise MalformedMessage(f"context.{key} must be a string")
    return dict(context)


_STT_FIELDS: Final = {
    "fake": frozenset({"backend"}),
    "whisper": frozenset({"backend", "model", "device", "compute_type"}),
    "whispercpp": frozenset({"backend", "base_url"}),
}
_LLM_FIELDS: Final = {
    "fake": frozenset({"backend"}),
    "openai": frozenset({"backend", "base_url", "model", "temperature", "api_key"}),
}


def parse_model_slot(slot: str, raw: dict[str, Any]) -> dict[str, Any]:
    """One model slot as the console sends it, checked field by field.

    ``language`` is not accepted: each profile sets it. ``api_key`` omitted
    means keep the one there is, ``""`` remove it. ``context_tokens`` belongs
    to the hint model only: it is the size the hint server was started with.
    """
    where = f"models {slot}"
    if slot == "stt":
        backend = _require_choice(raw, "backend", STT_BACKENDS)
        _reject_unknown(raw, _STT_FIELDS[backend], where)
        out: dict[str, Any] = {"backend": backend}
        if backend == "whispercpp":
            out["base_url"] = check_base_url(_require(raw, "base_url", str))
        for key in ("model", "device", "compute_type"):
            if key in raw:
                out[key] = _require(raw, key, str).strip()
        return out
    if slot not in {"llm", "assistant"}:
        raise MalformedMessage(f"unknown model slot {slot!r}")
    backend = _require_choice(raw, "backend", LLM_BACKENDS)
    known = _LLM_FIELDS[backend] | ({"context_tokens"} if slot == "llm" else frozenset())
    _reject_unknown(raw, known, where)
    out = {"backend": backend}
    if backend == "openai":
        out["base_url"] = check_base_url(_require(raw, "base_url", str))
        model = _require(raw, "model", str).strip()
        if not model:
            raise MalformedMessage(f"{where}: model must not be empty")
        out["model"] = model
        if "temperature" in raw:
            temperature = _require(raw, "temperature", (int, float))
            if isinstance(temperature, bool) or not 0 <= temperature <= MAX_TEMPERATURE:
                raise MalformedMessage(f"{where}: temperature must be between 0 and {MAX_TEMPERATURE}")
            out["temperature"] = float(temperature)
        if "api_key" in raw:
            out["api_key"] = _require(raw, "api_key", str).strip()
    if "context_tokens" in raw:
        tokens = _require(raw, "context_tokens", int)
        if tokens <= 0:
            raise MalformedMessage(f"{where}: context_tokens must be a positive integer")
        out["context_tokens"] = tokens
    return out


def check_base_url(url: str) -> str:
    """``http(s)://host[:port][/]``, nothing more: no path, query or credentials.

    A password in a URL ends up in logs and in the console's screen; a path is
    not how any of the supported servers is addressed.
    """
    from urllib.parse import urlsplit

    url = url.strip()
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError as exc:
        raise MalformedMessage(f"base_url {url!r} is not a valid address: {exc}") from exc
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise MalformedMessage(f"base_url {url!r} must be http(s)://host[:port]")
    if parts.username is not None or parts.password is not None:
        raise MalformedMessage("base_url must not carry credentials; use api_key")
    if parts.path not in {"", "/"} or parts.query or parts.fragment:
        raise MalformedMessage(f"base_url {url!r} must be http(s)://host[:port], with no path")
    del port
    return url.rstrip("/")


def _require_identifier(obj: dict[str, Any], key: str) -> str:
    """A non-empty id that cannot address anything outside its directory.

    Checked here as well as in the profile store. The store is the authority,
    but a malformed id should be refused as a protocol error rather than
    reaching the filesystem layer to be refused there.
    """
    value = _require(obj, key, str)
    if not value or value in {".", ".."} or "/" in value or "\\" in value:
        raise MalformedMessage(f"{key} is not a valid identifier: {value!r}")
    return value
