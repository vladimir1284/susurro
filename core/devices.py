"""Audio devices the core captures itself, and their levels.

The first real meeting (2026-11-23) lost a lane to a Bluetooth headset that
disconnected, ran 45 minutes on a microphone that delivered exact zeros, and
needed ``pactl`` and two restarts to change device mid-call. All three came
from capture being a separate process, configured once on its command line,
that nobody watches during a meeting.

So when the core runs on the machine with the devices, it captures them
itself: the console lists the sources, shows a live level for each, picks one
per lane, and can change it mid-call. ``susurro-capture`` remains for replays
and for capturing on another machine; a lane held by it is refused here, as a
second capture client would be.

Three things here, each testable without an audio server:

* :func:`parse_inventory` -- what PulseAudio (or PipeWire's PulseAudio layer)
  offers: input sources, sink monitors, and which application plays where.
* :class:`LevelMeter` -- peak and RMS of what a source delivers, plus the two
  faults seen on real devices: exact digital silence and a DC offset.
* :class:`DeviceManager` -- runs one reader per source being metered, feeds the
  selected ones to the core's lanes, and reopens a source that ends or fails
  instead of letting its lane die in silence.

Levels are metered only for sources that are already open for a lane, or while
a console has the device panel open: an idle core does not hold every
microphone on the machine open.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
import os
import shutil
import subprocess
from array import array
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol

from core import protocol

log = logging.getLogger("susurro.devices")

Kind = Literal["input", "monitor"]
LaneStatus = Literal["off", "ok", "retrying", "busy"]

#: The selection that makes the far lane follow the meeting: the monitor of the
#: sink a browser plays through, reopened when the browser moves to another
#: sink (a Bluetooth headset connecting, or dropping).
AUTO: Literal["auto"] = "auto"

#: Applications that a video call plays through. Matched against the start of
#: ``application.process.binary`` and ``application.name``, lowercased.
CALL_APPS: tuple[str, ...] = (
    "chrome", "google-chrome", "chromium", "firefox", "brave", "msedge",
    "microsoft-edge", "opera", "vivaldi", "zoom", "teams", "skype", "slack",
    "discord", "safari", "arc",
)

#: Lowest level reported, in dBFS. Digital silence has no logarithm.
FLOOR_DB = -90.0

#: Seconds of exact zeros after which an input source is called dead. A real
#: microphone always has a noise floor; the CSCTEK input of 2026-11-23 gave
#: rms 0, max 0 for 45 minutes. Monitors are exempt: an idle sink is silent.
ZEROS_FAULT_S = 2.0

#: Mean sample value, as a fraction of full scale, past which a source is
#: called broken. A webcam microphone (2026-11-18) delivered speech riding at
#: ~87 % of full scale.
DC_FAULT = 0.05

#: How often levels are sent to the console. Ten a second reads as live on a
#: bar and costs a few hundred bytes a second.
LEVELS_INTERVAL_S = 0.1

#: How often the device list is read again while a console looks at it or the
#: far lane follows the browser. Plugging a headset in shows up within this.
INVENTORY_INTERVAL_S = 2.0

#: Reopening a source that ended: first delay and ceiling.
REOPEN_DELAY_S = 1.0
REOPEN_MAX_S = 15.0

#: Frames buffered between a source's reader thread and the event loop: one
#: second. Past that the oldest is dropped, as the capture client does.
QUEUE_FRAMES = 50

FRAME_SECONDS = 0.02

#: Frames a reopened source must deliver before its retry delay resets: 1 s.
HEALTHY_FRAMES = 50

#: The speech probe: how long it listens, how loud the loudest window of the
#: winning input must be, and how far above that input's own quietest window.
#: The rise is what tells a microphone from a louder input that only hums.
PROBE_S = 3.0
PROBE_MIN_DB = -50.0
PROBE_MIN_RISE_DB = 10.0

#: Stands in for a console while a probe meters every input.
_PROBE_WATCHER = object()


def default_remember_path() -> Path:
    """Where the last selection is kept: ``$XDG_STATE_HOME/susurro``."""
    base = os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state"
    return Path(base) / "susurro" / "devices.json"


# --------------------------------------------------------------------------- #
# Inventory
# --------------------------------------------------------------------------- #


@dataclass(frozen=True, slots=True)
class Source:
    name: str
    label: str
    kind: Kind
    #: For a monitor, the sink it listens to.
    sink: str | None = None


@dataclass(frozen=True, slots=True)
class Inventory:
    sources: tuple[Source, ...] = ()
    default_source: str | None = None
    default_sink: str | None = None
    #: Sink name -> applications playing through it, as the audio server names
    #: them.
    playing: dict[str, tuple[str, ...]] = field(default_factory=dict)
    #: Process id -> the source its recording stream is attached to *now*.
    #: Not part of equality: streams come and go without the device list
    #: changing, and only the device list is republished.
    captures: dict[int, str] = field(default_factory=dict, compare=False)

    def get(self, name: str) -> Source | None:
        return next((s for s in self.sources if s.name == name), None)

    def monitor_of(self, sink: str | None) -> Source | None:
        if sink is None:
            return None
        return next(
            (s for s in self.sources if s.kind == "monitor" and s.sink == sink), None
        )

    def apps_on(self, source: Source) -> tuple[str, ...]:
        return self.playing.get(source.sink or "", ()) if source.kind == "monitor" else ()

    def call_sink(self) -> str | None:
        """The sink a call application plays through, if exactly one does.

        Two sinks playing a browser at once (a video in one tab, the call in
        another) cannot be told apart from here; then nothing is claimed.
        """
        sinks = [
            sink for sink, apps in self.playing.items()
            if any(_is_call_app(app) for app in apps)
        ]
        return sinks[0] if len(sinks) == 1 else None


def _is_call_app(app: str) -> bool:
    lowered = app.lower()
    return any(lowered.startswith(name) for name in CALL_APPS)


def parse_inventory(
    sources: list[dict[str, Any]],
    sinks: list[dict[str, Any]],
    sink_inputs: list[dict[str, Any]],
    info: dict[str, Any],
    source_outputs: list[dict[str, Any]] | None = None,
) -> Inventory:
    """Build an inventory from ``pactl -f json`` output.

    Field names are those of pactl 15.99 against PulseAudio, checked on the
    machine this was written for. A source is a monitor when its
    ``device.class`` says so; its sink is found through the sinks' own
    ``monitor_source``, which is the one field both sides agree on.
    """
    monitor_to_sink = {
        sink.get("monitor_source", ""): sink.get("name", "") for sink in sinks
    }
    index_to_sink = {sink.get("index"): sink.get("name", "") for sink in sinks}

    parsed: list[Source] = []
    for raw in sources:
        name = raw.get("name") or ""
        if not name:
            continue
        properties = raw.get("properties") or {}
        is_monitor = (
            properties.get("device.class") == "monitor"
            or name in monitor_to_sink
            or name.endswith(".monitor")
        )
        parsed.append(
            Source(
                name=name,
                label=raw.get("description") or name,
                kind="monitor" if is_monitor else "input",
                sink=monitor_to_sink.get(name) if is_monitor else None,
            )
        )

    playing: dict[str, list[str]] = {}
    for stream in sink_inputs:
        sink = index_to_sink.get(stream.get("sink"))
        if not sink:
            continue
        properties = stream.get("properties") or {}
        app = (
            properties.get("application.process.binary")
            or properties.get("application.name")
            or ""
        )
        if app and app not in playing.setdefault(sink, []):
            playing[sink].append(app)

    index_to_source = {raw.get("index"): raw.get("name") or "" for raw in sources}
    captures: dict[int, str] = {}
    for stream in source_outputs or ():
        source = index_to_source.get(stream.get("source"))
        pid = (stream.get("properties") or {}).get("application.process.id")
        if source and pid:
            with contextlib.suppress(TypeError, ValueError):
                captures[int(pid)] = source

    return Inventory(
        sources=tuple(parsed),
        default_source=info.get("default_source_name") or None,
        default_sink=info.get("default_sink_name") or None,
        playing={sink: tuple(apps) for sink, apps in playing.items()},
        captures=captures,
    )


def pulse_available() -> bool:
    return shutil.which("pactl") is not None and shutil.which("parec") is not None


def _pactl_json(*args: str) -> Any:
    result = subprocess.run(
        ["pactl", "-f", "json", *args],
        capture_output=True, text=True, timeout=5, check=False,
    )
    if result.returncode != 0:
        raise OSError(f"pactl {' '.join(args)} failed: {result.stderr.strip()}")
    return json.loads(result.stdout or "null")


def read_inventory() -> Inventory:
    """Ask the audio server. Blocking: call it on a worker thread."""
    return parse_inventory(
        _pactl_json("list", "sources") or [],
        _pactl_json("list", "sinks") or [],
        _pactl_json("list", "sink-inputs") or [],
        _pactl_json("info") or {},
        _pactl_json("list", "source-outputs") or [],
    )


# --------------------------------------------------------------------------- #
# Recommendation
# --------------------------------------------------------------------------- #


@dataclass(frozen=True, slots=True)
class Recommendation:
    source: str | None
    #: Why, as a code the console words: ``call_app`` (the far monitor of the
    #: sink a call application plays through), ``default_sink``,
    #: ``default_source``, ``loudest_input`` (the default input is faulty or
    #: missing), ``speech`` (a speech probe heard the user on it),
    #: ``unmeasured`` (nothing metered yet; a guess), ``none``.
    reason: str

    def to_dict(self) -> dict[str, str | None]:
        return {"source": self.source, "reason": self.reason}


def recommend_far(inventory: Inventory) -> Recommendation:
    monitor = inventory.monitor_of(inventory.call_sink())
    if monitor is not None:
        return Recommendation(monitor.name, "call_app")
    monitor = inventory.monitor_of(inventory.default_sink)
    if monitor is not None:
        return Recommendation(monitor.name, "default_sink")
    return Recommendation(None, "none")


def recommend_mic(
    inventory: Inventory,
    levels: dict[str, dict[str, Any]],
    heard: str | None = None,
) -> Recommendation:
    """The input most likely to be the user's microphone.

    Only what is measurably wrong is ruled out: a monitor, exact zeros, a DC
    offset. Between two working inputs only the user's voice tells which one
    they speak into: ``heard`` is the input a speech probe heard rise, and wins
    while it is still there and healthy. Without one the default wins, and a
    level bar is how the user checks.
    """
    inputs = [s for s in inventory.sources if s.kind == "input"]
    if not inputs:
        return Recommendation(None, "none")

    def healthy(source: Source) -> bool:
        level = levels.get(source.name)
        return level is None or level.get("fault") is None

    voiced = inventory.get(heard or "")
    if voiced is not None and voiced.kind == "input" and healthy(voiced):
        return Recommendation(voiced.name, "speech")

    measured = [s for s in inputs if s.name in levels and healthy(s)]
    default = inventory.get(inventory.default_source or "")
    if default is not None and default.kind == "input" and healthy(default):
        return Recommendation(
            default.name, "default_source" if default.name in levels else "unmeasured"
        )
    if measured:
        loudest = max(measured, key=lambda s: levels[s.name].get("rms", FLOOR_DB))
        return Recommendation(loudest.name, "loudest_input")
    unmeasured = [s for s in inputs if s.name not in levels]
    if unmeasured:
        return Recommendation(unmeasured[0].name, "unmeasured")
    return Recommendation(None, "none")


# --------------------------------------------------------------------------- #
# Levels
# --------------------------------------------------------------------------- #


def _db(value: float) -> float:
    if value <= 0:
        return FLOOR_DB
    return max(FLOOR_DB, 20 * math.log10(value))


class LevelMeter:
    """Peak and RMS since the last read, and how long the source has been
    exactly zero.

    Pure Python on purpose: a few sources at 50 frames a second is well within
    it, and the core's base install has no numpy.
    """

    def __init__(self) -> None:
        self._peak = 0
        self._sum_squares = 0.0
        self._sum = 0
        self._count = 0
        self.zero_frames = 0

    def push(self, pcm: bytes) -> None:
        samples = array("h")
        samples.frombytes(pcm[: len(pcm) // 2 * 2])
        if not samples:
            return
        peak = max(max(samples), -min(samples))
        if peak == 0:
            self.zero_frames += 1
        else:
            self.zero_frames = 0
        self._peak = max(self._peak, peak)
        self._sum_squares += sum(x * x for x in samples)
        self._sum += sum(samples)
        self._count += len(samples)

    @property
    def zero_seconds(self) -> float:
        return self.zero_frames * FRAME_SECONDS

    def read(self, kind: Kind) -> dict[str, Any]:
        """Levels since the previous read, in dBFS, and a fault if any.

        A window with no frames repeats nothing: it reports the floor, which
        is what a source that stopped delivering sounds like.
        """
        if self._count:
            rms = math.sqrt(self._sum_squares / self._count) / 32768
            mean = abs(self._sum / self._count) / 32768
        else:
            rms = mean = 0.0
        fault = None
        if kind == "input" and self.zero_seconds >= ZEROS_FAULT_S:
            fault = "zeros"
        elif mean > DC_FAULT:
            fault = "dc"
        level = {
            "peak": round(_db(self._peak / 32768), 1),
            "rms": round(_db(rms), 1),
            "fault": fault,
        }
        self._peak = 0
        self._sum_squares = 0.0
        self._sum = 0
        self._count = 0
        return level


# --------------------------------------------------------------------------- #
# Running sources
# --------------------------------------------------------------------------- #


class FrameSource(Protocol):
    """What ``capture.backends`` sources provide."""

    def frames(self) -> Iterator[bytes]: ...

    def close(self) -> None: ...


class LaneSink(Protocol):
    """The core's side of a lane fed from here."""

    async def local_lane_open(self, lane: str) -> None: ...

    async def local_lane_frame(self, lane: str, pcm: bytes) -> None: ...

    async def local_lane_close(self, lane: str) -> None: ...


def pulse_source(name: str) -> FrameSource:
    from capture.backends.pulse import PulseSource

    return PulseSource(name, label=name)


class LaneBusy(Exception):
    code = "lane_busy"


class DeviceError(Exception):
    code = "device_error"


async def read_source(
    source: FrameSource, on_frame: Callable[[bytes], Awaitable[None]]
) -> None:
    """Deliver a source's frames until it ends. Raises what the source raised.

    The source is a blocking iterator (a pipe from ``parec``), so it is pulled
    on a worker thread. An exception there is carried across to the caller:
    left in the thread, the reader would wait for a frame that never comes,
    which is exactly how a lane died in silence on 2026-11-23.
    """
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[bytes | BaseException | None] = asyncio.Queue(
        maxsize=QUEUE_FRAMES
    )

    def offer(item: bytes | BaseException | None) -> None:
        if queue.full():
            with contextlib.suppress(asyncio.QueueEmpty):
                queue.get_nowait()
        with contextlib.suppress(asyncio.QueueFull):
            queue.put_nowait(item)

    def pump() -> None:
        try:
            for frame in source.frames():
                loop.call_soon_threadsafe(offer, frame)
        except BaseException as exc:  # noqa: BLE001 - handed to the loop
            loop.call_soon_threadsafe(offer, exc)
            return
        loop.call_soon_threadsafe(offer, None)

    thread = asyncio.ensure_future(asyncio.to_thread(pump))
    try:
        while True:
            item = await queue.get()
            if item is None:
                return
            if isinstance(item, BaseException):
                raise item
            await on_frame(item)
    finally:
        source.close()
        # The thread ends once the source is closed; not waiting for it would
        # leave a reader on a dead pipe behind every reopen. asyncio.wait, not
        # wait_for: on Python 3.11 wait_for can swallow a cancellation that
        # lands as the thread finishes (bpo-42130), and the reader then never
        # stops.
        await asyncio.wait({thread}, timeout=2)


@dataclass
class _Reader:
    """One source being read: for a lane, for the device panel, or both."""

    name: str
    kind: Kind
    meter: LevelMeter = field(default_factory=LevelMeter)
    lanes: set[str] = field(default_factory=set)
    metered: bool = False
    task: asyncio.Task[None] | None = None
    status: LaneStatus = "ok"
    stopped: bool = False
    #: What is open right now, so the stream can be checked and closed.
    source: FrameSource | None = None
    #: Set to cut a retry wait short: the device came back.
    wake: asyncio.Event = field(default_factory=asyncio.Event)


@dataclass
class DeviceManager:
    sink: LaneSink
    #: Called with a ``devices`` event and a ``levels`` event to broadcast.
    publish: Callable[[str], Awaitable[None]]
    open_source: Callable[[str], FrameSource] = pulse_source
    inventory_reader: Callable[[], Inventory] = read_inventory
    levels_interval_s: float = LEVELS_INTERVAL_S
    inventory_interval_s: float = INVENTORY_INTERVAL_S
    reopen_delay_s: float = REOPEN_DELAY_S
    probe_s: float = PROBE_S
    #: Where the console's last choice per lane is kept across restarts;
    #: ``None`` keeps nothing.
    remember: Path | None = None

    inventory: Inventory = field(default_factory=Inventory)
    #: Per lane, what was asked for: a source name, ``auto``, or ``None``.
    selected: dict[str, str | None] = field(
        default_factory=lambda: {"mic": None, "far": None}
    )
    #: Per lane, the source actually open.
    active: dict[str, str | None] = field(
        default_factory=lambda: {"mic": None, "far": None}
    )
    _readers: dict[str, _Reader] = field(default_factory=dict)
    _lanes_open: set[str] = field(default_factory=set)
    _busy: set[str] = field(default_factory=set)
    _watchers: set[object] = field(default_factory=set)
    _ticker: asyncio.Task[None] | None = None
    _last_levels: dict[str, dict[str, Any]] = field(default_factory=dict)
    _last_mic_recommendation: Recommendation | None = None
    #: The last speech probe, as sent in the ``devices`` event.
    _probe: dict[str, Any] | None = None
    #: While a probe listens: when it ends, and each input's rms per window.
    _probe_deadline: float | None = None
    _probe_windows: dict[str, list[float]] = field(default_factory=dict)
    #: The input the last probe heard the user on.
    _heard: str | None = None
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    #: What each lane captures when the core starts (``[capture]`` mic/far).
    initial: dict[str, str | None] = field(default_factory=dict)

    async def start(self) -> None:
        """Open the configured lanes. A source that is not there yet is
        selected anyway: it opens when it appears, which is what a headset
        plugged in after the core started should do."""
        await self.refresh()
        # The config names a lane on purpose; the file only says what was last
        # picked in the console, so it fills the lanes the config leaves open.
        choices = {**self._load_remembered(), **{
            lane: choice for lane, choice in self.initial.items() if choice is not None
        }}
        for lane, choice in choices.items():
            if choice is None:
                continue
            try:
                await self.select(lane, choice, must_exist=False, save=False)
            except DeviceError as exc:
                log.warning("[capture] %s: %s", lane, exc)

    # -- console-facing ------------------------------------------------------ #

    async def refresh(self) -> None:
        try:
            self.inventory = await asyncio.to_thread(self.inventory_reader)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            log.warning("could not list audio devices: %s", exc)

    async def watch(self, watcher: object) -> None:
        """A console opened the device panel: meter every source."""
        self._watchers.add(watcher)
        await self.refresh()
        await self._sync_metering()
        self._ensure_ticker()
        await self.publish(self.devices_event())

    async def unwatch(self, watcher: object) -> None:
        if watcher not in self._watchers:
            return
        self._watchers.discard(watcher)
        await self._sync_metering()

    async def select(
        self, lane: str, choice: str | None, *, must_exist: bool = True, save: bool = True
    ) -> None:
        """Point a lane at a source, ``auto`` (far only), or nothing.

        Takes effect at once, mid-call included: the old source is closed,
        what it had already delivered is transcribed, and the new one opens.
        """
        if choice == AUTO and lane != "far":
            raise DeviceError("only the far lane can follow the call automatically")
        await self.refresh()
        if must_exist and choice not in (None, AUTO) and self.inventory.get(choice) is None:
            raise DeviceError(f"no audio source named {choice!r}")
        async with self._lock:
            self.selected[lane] = choice
            await self._apply(lane)
        if save:
            await asyncio.to_thread(self._save_remembered)
        self._ensure_ticker()
        await self.publish(self.devices_event())

    async def probe(self) -> None:
        """Meter every input for ``probe_s`` while the user speaks.

        The result arrives in a later ``devices`` event. Asking again while
        one listens starts it over.
        """
        loop = asyncio.get_running_loop()
        self._probe_deadline = loop.time() + self.probe_s
        # Each input starts from its level just before, when the panel had it
        # metered: a user who speaks the whole time still shows a rise.
        self._probe_windows = {
            name: [level["rms"]] for name, level in self._last_levels.items()
        }
        self._probe = {"state": "listening", "seconds": self.probe_s}
        self._watchers.add(_PROBE_WATCHER)
        await self.refresh()
        await self._sync_metering()
        self._ensure_ticker()
        await self.publish(self.devices_event())

    def recommendation(self, lane: str) -> Recommendation:
        if lane == "far":
            return recommend_far(self.inventory)
        return recommend_mic(self.inventory, self._last_levels, self._heard)

    async def close(self) -> None:
        if self._ticker is not None:
            self._ticker.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._ticker
            self._ticker = None
        self._watchers.clear()
        self._probe_deadline = None
        async with self._lock:
            for lane in ("mic", "far"):
                # Shutting down is not a choice: the file keeps the last one.
                self.selected[lane] = None
                await self._apply(lane)
        for name in list(self._readers):
            await self._stop_reader(name)

    async def lane_released(self, lane: str) -> None:
        """A capture client let go of a lane this manager wanted: take it."""
        if lane not in self._busy:
            return
        async with self._lock:
            await self._apply(lane)
        await self.publish(self.devices_event())

    def lane_status(self, lane: str) -> LaneStatus:
        if lane in self._busy:
            return "busy"
        name = self.active.get(lane)
        if name is None:
            return "off"
        reader = self._readers.get(name)
        return reader.status if reader is not None else "off"

    def devices_event(self) -> str:
        inventory = self.inventory
        recommended = {
            "mic": self.recommendation("mic").to_dict(),
            "far": self.recommendation("far").to_dict(),
        }
        return protocol.devices(
                sources=[
                    {
                        "name": s.name,
                        "label": s.label,
                        "kind": s.kind,
                        "default": s.name == inventory.default_source
                        or (s.kind == "monitor" and s.sink == inventory.default_sink),
                        "apps": list(inventory.apps_on(s)),
                    }
                    for s in inventory.sources
                ],
                lanes={
                    lane: {
                        "selected": self.selected[lane],
                        "source": self.active[lane],
                        "status": self.lane_status(lane),
                    }
                    for lane in ("mic", "far")
                },
                recommended=recommended,
                probe=self._probe,
        )

    def levels_event(self) -> str:
        return protocol.levels(self._last_levels)

    # -- internals ----------------------------------------------------------- #

    def _resolve(self, lane: str) -> str | None:
        choice = self.selected[lane]
        if choice == AUTO:
            return recommend_far(self.inventory).source
        return choice

    async def _apply(self, lane: str) -> None:
        """Make the lane's open source match its selection. Under the lock."""
        target = self._resolve(lane)
        current = self.active[lane]
        if target == current and (target is None or lane in self._lanes_open):
            return
        if current is not None:
            self.active[lane] = None
            reader = self._readers.get(current)
            if reader is not None:
                reader.lanes.discard(lane)
            await self._release_reader(current)
        if lane in self._lanes_open:
            self._lanes_open.discard(lane)
            await self.sink.local_lane_close(lane)
        was_busy = lane in self._busy
        self._busy.discard(lane)
        if target is None:
            return
        try:
            await self.sink.local_lane_open(lane)
        except LaneBusy:
            self._busy.add(lane)
            if not was_busy:
                log.warning(
                    "lane %s is held by a capture client; not opening %s", lane, target
                )
            return
        self._lanes_open.add(lane)
        self.active[lane] = target
        reader = self._start_reader(target)
        reader.lanes.add(lane)
        log.info("lane %s now captures %s", lane, target)

    def _kind_of(self, name: str) -> Kind:
        source = self.inventory.get(name)
        if source is not None:
            return source.kind
        return "monitor" if name.endswith(".monitor") or name.startswith("tap:") else "input"

    def _start_reader(self, name: str) -> _Reader:
        reader = self._readers.get(name)
        if reader is None:
            reader = _Reader(name=name, kind=self._kind_of(name))
            self._readers[name] = reader
            reader.task = asyncio.create_task(self._run_reader(reader))
        return reader

    async def _release_reader(self, name: str) -> None:
        reader = self._readers.get(name)
        if reader is not None and not reader.lanes and not reader.metered:
            await self._stop_reader(name)

    async def _stop_reader(self, name: str) -> None:
        reader = self._readers.pop(name, None)
        self._last_levels.pop(name, None)
        if reader is None or reader.task is None:
            return
        reader.stopped = True
        reader.task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await reader.task

    async def _sync_metering(self) -> None:
        """Meter every source while someone watches; only lanes' otherwise."""
        wanted = {s.name for s in self.inventory.sources} if self._watchers else set()
        for name in wanted:
            self._start_reader(name).metered = True
        for name, reader in list(self._readers.items()):
            if name not in wanted:
                reader.metered = False
                await self._release_reader(name)

    async def _run_reader(self, reader: _Reader) -> None:
        """Read a source for as long as it is wanted, reopening it when it ends.

        A source ending is a failure here, never the end of the lane: the
        device went away (a headset disconnecting) or the audio server
        restarted. Retrying the same name brings it back when the device
        returns; ``auto`` re-resolves the far lane at the next inventory tick.
        """
        delay = self.reopen_delay_s
        delivered = 0

        async def deliver(pcm: bytes) -> None:
            nonlocal delay, delivered
            reader.meter.push(pcm)
            delivered += 1
            if reader.status != "ok":
                reader.status = "ok"
                log.info("source %s is delivering again", reader.name)
                await self.publish(self.devices_event())
            if delivered == HEALTHY_FRAMES:
                # Only a source that kept going earns a short retry again; one
                # that opens, says a little and ends must keep backing off.
                delay = self.reopen_delay_s
            for lane in tuple(reader.lanes):
                await self.sink.local_lane_frame(lane, pcm)

        while not reader.stopped:
            delivered = 0
            try:
                source = self.open_source(reader.name)
                reader.source = source
                await read_source(source, deliver)
                problem = "ended"
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - every failure is retried
                problem = f"failed: {exc}"
            finally:
                reader.source = None
            first = reader.status == "ok"
            reader.status = "retrying"
            (log.warning if reader.lanes else log.info)(
                "source %s %s; reopening in %.0fs", reader.name, problem, delay
            )
            if first:
                await self.publish(self.devices_event())
            reader.wake.clear()
            # asyncio.wait, not wait_for, for the reason given in read_source.
            waiter = asyncio.ensure_future(reader.wake.wait())
            try:
                await asyncio.wait({waiter}, timeout=delay)
            finally:
                waiter.cancel()
            delay = min(delay * 2, REOPEN_MAX_S)

    def _ensure_ticker(self) -> None:
        if self._ticker is None or self._ticker.done():
            self._ticker = asyncio.create_task(self._tick())

    async def _tick(self) -> None:
        """Levels ten times a second; the device list every couple of seconds."""
        since_inventory = 0.0
        while self._readers or self._watchers:
            await asyncio.sleep(self.levels_interval_s)
            self._last_levels = {
                name: reader.meter.read(reader.kind)
                for name, reader in self._readers.items()
            }
            await self.publish(self.levels_event())
            if self._probe_deadline is not None:
                await self._probe_step()
            # A recommendation made before anything was measured ("unmeasured")
            # changes once levels arrive, or when a source turns faulty.
            mic = self.recommendation("mic")
            if mic != self._last_mic_recommendation:
                self._last_mic_recommendation = mic
                await self.publish(self.devices_event())
            since_inventory += self.levels_interval_s
            if since_inventory >= self.inventory_interval_s:
                since_inventory = 0.0
                if (
                    self._watchers
                    or AUTO in self.selected.values()
                    or any(r.lanes for r in self._readers.values())
                ):
                    await self._reinventory()

    async def _reinventory(self) -> None:
        before = self.inventory
        await self.refresh()
        changed = self.inventory != before
        async with self._lock:
            if AUTO in self.selected.values():
                previous = self.active["far"]
                await self._apply("far")
                if self.active["far"] != previous:
                    log.warning(
                        "far lane follows the call to %s (was %s)",
                        self.active["far"], previous,
                    )
                    changed = True
            if self._watchers:
                await self._sync_metering()
            self._check_streams()
        if changed:
            await self.publish(self.devices_event())

    def _check_streams(self) -> None:
        """Reopen streams the audio server moved; wake retries whose device is back.

        Unplugging a device does not end ``parec``: PulseAudio moves its stream
        to the fallback source and keeps it running, and does not move it back
        when the device returns (2026-12-02: the fifine was replugged mid-call
        and the mic lane went on recording the CSCTEK input). So the stream's
        actual source is read back by process id, and a stream found anywhere
        but on its own source is closed; the reader's loop reopens it on the
        right one, or keeps retrying until that one returns.
        """
        present = {s.name for s in self.inventory.sources}
        for reader in self._readers.values():
            pid = getattr(reader.source, "pid", None)
            actual = self.inventory.captures.get(pid) if pid is not None else None
            if reader.source is not None and actual is not None and actual != reader.name:
                (log.warning if reader.lanes else log.info)(
                    "source %s: the audio server moved its stream to %s; reopening",
                    reader.name, actual,
                )
                reader.source.close()
            elif reader.status == "retrying" and reader.name in present:
                reader.wake.set()

    async def _probe_step(self) -> None:
        """Record one window of every input; at the deadline, pick one."""
        for name, level in self._last_levels.items():
            if self._kind_of(name) == "input" and level.get("fault") is None:
                self._probe_windows.setdefault(name, []).append(level["rms"])
        assert self._probe_deadline is not None
        if asyncio.get_running_loop().time() < self._probe_deadline:
            return
        self._probe_deadline = None
        self._heard = self._probe_winner()
        self._probe = (
            {"state": "heard", "source": self._heard}
            if self._heard is not None
            else {"state": "silent"}
        )
        log.info("speech probe: %s", self._heard or "no input rose")
        self._watchers.discard(_PROBE_WATCHER)
        await self._sync_metering()
        await self.publish(self.devices_event())

    def _probe_winner(self) -> str | None:
        """The loudest input among those that rose with the user's voice.

        Loudest, not the one that rose most: a laptop's built-in microphone
        hears the user too, from further away.
        """
        best: tuple[float, str] | None = None
        for name, windows in self._probe_windows.items():
            if len(windows) < 2 or self.inventory.get(name) is None:
                continue
            loudest = max(windows)
            if loudest < PROBE_MIN_DB or loudest - min(windows) < PROBE_MIN_RISE_DB:
                continue
            if best is None or loudest > best[0]:
                best = (loudest, name)
        return best[1] if best is not None else None

    # -- remembering --------------------------------------------------------- #

    def _load_remembered(self) -> dict[str, str | None]:
        if self.remember is None:
            return {}
        try:
            data = json.loads(self.remember.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as exc:
            log.warning("ignoring %s: %s", self.remember, exc)
            return {}
        if not isinstance(data, dict):
            return {}
        return {
            lane: data[lane]
            for lane in ("mic", "far")
            if lane in data and (data[lane] is None or isinstance(data[lane], str))
            and not (lane == "mic" and data[lane] == AUTO)
        }

    def _save_remembered(self) -> None:
        if self.remember is None:
            return
        try:
            self.remember.parent.mkdir(parents=True, exist_ok=True)
            partial = self.remember.with_suffix(".tmp")
            partial.write_text(json.dumps(self.selected), encoding="utf-8")
            partial.replace(self.remember)
        except OSError as exc:
            log.warning("could not remember the device choice in %s: %s", self.remember, exc)
