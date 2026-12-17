"""The core capturing its own devices: inventory, levels, lanes that recover.

No audio server is needed: sources are fakes that yield frames, end, or raise,
and the inventory is built from ``pactl -f json`` output captured on the
machine this was written for (PulseAudio 15.99, 2026-11-24).
"""

from __future__ import annotations

import asyncio
import json
import math
import threading
import time
from array import array
from collections.abc import AsyncIterator, Iterator

import pytest
import websockets

from core import protocol as p
from core.devices import (
    DeviceError,
    DeviceManager,
    Inventory,
    LaneBusy,
    LevelMeter,
    Source,
    parse_inventory,
    read_source,
    recommend_far,
    recommend_mic,
)
from core.llm.fake import CannedHintGenerator
from core.server import Core, serve_core
from core.session.profiles import ProfileStore
from core.stt.fake import ScriptedRecognizer, ScriptedUtterance
from tests.test_server import FIXTURES, TOKEN, await_phase, drain, go_live, open_console

CSCTEK_SINK = "alsa_output.usb-CSCTEK_USB_Audio_and_HID_A34004801402-00.analog-stereo"
CSCTEK_MIC = "alsa_input.usb-CSCTEK_USB_Audio_and_HID_A34004801402-00.mono-fallback"
HDMI_SINK = "alsa_output.pci-0000_00_1f.3.hdmi-stereo-extra1"
BT_SINK = "bluez_sink.41_42_F9_1D_58_ED.a2dp_sink"
FIFINE = "alsa_input.usb-MV-SILICON_fifine_Microphone-00.analog-stereo"


def frame(value: int = 1000) -> bytes:
    """20 ms of a square wave at ``value``; 0 is digital silence."""
    return array("h", [value if i % 2 else -value for i in range(320)]).tobytes()


def pactl_output(
    *, sinks: tuple[str, ...] = (CSCTEK_SINK, HDMI_SINK),
    inputs: tuple[str, ...] = (CSCTEK_MIC,),
    chrome_on: str | None = None,
    default_source: str = CSCTEK_MIC,
    default_sink: str = CSCTEK_SINK,
    captures: dict[int, str] | None = None,
) -> tuple[list, list, list, dict, list]:
    """Shaped like pactl 15.99's JSON: a source's ``monitor_source`` names the
    sink it monitors, and a sink's names its monitor."""
    sink_rows = [
        {"index": i, "name": name, "description": name,
         "monitor_source": f"{name}.monitor"}
        for i, name in enumerate(sinks, start=1)
    ]
    sources = [
        {"index": 100 + i, "name": f"{name}.monitor", "description": f"Monitor of {name}",
         "monitor_source": name, "properties": {"device.class": "monitor"}}
        for i, name in enumerate(sinks)
    ] + [
        {"index": 200 + i, "name": name, "description": f"Mic {i}", "monitor_source": "",
         "properties": {"device.class": "sound"}}
        for i, name in enumerate(inputs)
    ]
    sink_inputs = []
    if chrome_on is not None:
        sink_inputs.append(
            {"index": 50, "sink": sinks.index(chrome_on) + 1,
             "properties": {"application.name": "Google Chrome",
                            "application.process.binary": "chrome"}}
        )
    info = {"default_sink_name": default_sink, "default_source_name": default_source}
    index_of = {row["name"]: row["index"] for row in sources}
    source_outputs = [
        {"index": 300 + i, "source": index_of[name],
         "properties": {"application.name": "parec", "application.process.id": str(pid)}}
        for i, (pid, name) in enumerate((captures or {}).items())
    ]
    return sources, sink_rows, sink_inputs, info, source_outputs


class TestInventory:
    def test_monitors_inputs_and_who_plays_where(self) -> None:
        inventory = parse_inventory(*pactl_output(chrome_on=HDMI_SINK))
        kinds = {s.name: (s.kind, s.sink) for s in inventory.sources}
        assert kinds[f"{CSCTEK_SINK}.monitor"] == ("monitor", CSCTEK_SINK)
        assert kinds[CSCTEK_MIC] == ("input", None)
        assert inventory.playing == {HDMI_SINK: ("chrome",)}
        assert inventory.call_sink() == HDMI_SINK

    def test_a_source_without_properties_is_still_classified(self) -> None:
        sources, sinks, inputs, info, _ = pactl_output()
        for row in sources:
            row.pop("properties")
        inventory = parse_inventory(sources, sinks, inputs, info)
        assert inventory.get(f"{HDMI_SINK}.monitor").kind == "monitor"
        assert inventory.get(CSCTEK_MIC).kind == "input"


class TestRecommendation:
    def test_far_follows_the_browser_not_the_default_sink(self) -> None:
        # 2026-11-23: the call played through Bluetooth while the default sink
        # was the USB speakers.
        inventory = parse_inventory(
            *pactl_output(sinks=(CSCTEK_SINK, BT_SINK), chrome_on=BT_SINK)
        )
        assert recommend_far(inventory).to_dict() == {
            "source": f"{BT_SINK}.monitor", "reason": "call_app",
        }

    def test_far_without_a_call_falls_back_to_the_default_sink(self) -> None:
        inventory = parse_inventory(*pactl_output())
        assert recommend_far(inventory).to_dict() == {
            "source": f"{CSCTEK_SINK}.monitor", "reason": "default_sink",
        }

    def test_a_default_microphone_of_zeros_is_not_recommended(self) -> None:
        # The CSCTEK input is the default source on that machine and delivers
        # exact zeros; the fifine is the microphone actually used.
        inventory = parse_inventory(*pactl_output(inputs=(CSCTEK_MIC, FIFINE)))
        levels = {
            CSCTEK_MIC: {"peak": -90.0, "rms": -90.0, "fault": "zeros"},
            FIFINE: {"peak": -30.0, "rms": -52.0, "fault": None},
        }
        assert recommend_mic(inventory, levels).to_dict() == {
            "source": FIFINE, "reason": "loudest_input",
        }

    def test_a_healthy_default_microphone_wins(self) -> None:
        inventory = parse_inventory(*pactl_output(inputs=(CSCTEK_MIC, FIFINE)))
        levels = {
            CSCTEK_MIC: {"peak": -40.0, "rms": -60.0, "fault": None},
            FIFINE: {"peak": -10.0, "rms": -30.0, "fault": None},
        }
        assert recommend_mic(inventory, levels).reason == "default_source"

    def test_an_unmeasured_guess_says_so(self) -> None:
        inventory = parse_inventory(*pactl_output())
        assert recommend_mic(inventory, {}).to_dict() == {
            "source": CSCTEK_MIC, "reason": "unmeasured",
        }

    def test_monitors_are_never_a_microphone(self) -> None:
        inventory = parse_inventory(*pactl_output(inputs=()))
        assert recommend_mic(inventory, {}).source is None


class TestLevelMeter:
    def test_levels_in_dbfs(self) -> None:
        meter = LevelMeter()
        meter.push(frame(16384))  # half of full scale, square: peak = rms
        level = meter.read("input")
        assert level["peak"] == pytest.approx(20 * math.log10(0.5), abs=0.1)
        assert level["rms"] == pytest.approx(level["peak"], abs=0.1)
        assert level["fault"] is None

    def test_exact_zeros_on_an_input_are_a_fault(self) -> None:
        meter = LevelMeter()
        for _ in range(100):  # 2 s
            meter.push(frame(0))
        assert meter.read("input")["fault"] == "zeros"

    def test_a_silent_monitor_is_just_an_idle_sink(self) -> None:
        meter = LevelMeter()
        for _ in range(500):
            meter.push(frame(0))
        assert meter.read("monitor") == {"peak": -90.0, "rms": -90.0, "fault": None}

    def test_one_real_sample_clears_the_zeros_fault(self) -> None:
        meter = LevelMeter()
        for _ in range(100):
            meter.push(frame(0))
        meter.push(frame(3))
        assert meter.read("input")["fault"] is None

    def test_a_dc_offset_is_a_fault(self) -> None:
        meter = LevelMeter()
        meter.push(array("h", [int(0.87 * 32767)] * 320).tobytes())
        assert meter.read("input")["fault"] == "dc"

    def test_each_read_covers_only_what_came_since_the_last(self) -> None:
        meter = LevelMeter()
        meter.push(frame(20000))
        meter.read("input")
        assert meter.read("input")["peak"] == -90.0


class FakeSource:
    """Yields ``frames`` then ends -- or raises, or blocks until closed."""

    def __init__(self, frames: list[bytes], *, then: str = "end") -> None:
        self._frames = frames
        self._then = then
        self.closed = threading.Event()
        #: Set by a rig that wants the stream found by process id.
        self.pid: int | None = None

    def frames(self) -> Iterator[bytes]:
        yield from self._frames
        if self._then == "raise":
            raise OSError("parec exited 1: Connection failure")
        if self._then == "block":
            self.closed.wait(5)

    def close(self) -> None:
        self.closed.set()


class TestReadSource:
    async def test_a_source_that_raises_is_reported_not_waited_on(self) -> None:
        # What left a lane hanging on queue.get() for ever: the exception
        # stayed in the reader thread.
        got: list[bytes] = []

        async def keep(pcm: bytes) -> None:
            got.append(pcm)

        with pytest.raises(OSError, match="Connection failure"):
            await asyncio.wait_for(
                read_source(FakeSource([frame()] * 3, then="raise"), keep), 2
            )
        assert len(got) == 3

    async def test_a_source_that_ends_returns(self) -> None:
        async def keep(pcm: bytes) -> None:
            pass

        source = FakeSource([frame()])
        await asyncio.wait_for(read_source(source, keep), 2)
        assert source.closed.is_set()


class FakeCore:
    """The lane side of the core, recording what it is told."""

    def __init__(self) -> None:
        self.events: list[tuple[str, str]] = []
        self.frames: dict[str, int] = {"mic": 0, "far": 0}
        self.busy: set[str] = set()

    async def local_lane_open(self, lane: str) -> None:
        if lane in self.busy:
            raise LaneBusy(lane)
        self.events.append(("open", lane))

    async def local_lane_frame(self, lane: str, pcm: bytes) -> None:
        self.frames[lane] += 1

    async def local_lane_close(self, lane: str) -> None:
        self.events.append(("close", lane))


class Rig:
    def __init__(self, **pactl) -> None:
        self.pactl = pactl
        self.opened: list[str] = []
        self.sources: dict[str, list[FakeSource]] = {}
        self.behaviour: dict[str, str] = {}
        self.sink = FakeCore()
        self.published: list[dict] = []

        async def publish(message: str) -> None:
            self.published.append(json.loads(message))

        def open_source(name: str) -> FakeSource:
            self.opened.append(name)
            source = FakeSource([frame()] * 5, then=self.behaviour.get(name, "block"))
            source.pid = 1000 + len(self.opened)
            self.sources.setdefault(name, []).append(source)
            return source

        self.manager = DeviceManager(
            sink=self.sink, publish=publish, open_source=open_source,
            inventory_reader=lambda: parse_inventory(*pactl_output(**self.pactl)),
            levels_interval_s=0.02, inventory_interval_s=0.05, reopen_delay_s=0.01,
        )

    def last(self, kind: str) -> dict:
        return next(e for e in reversed(self.published) if e["type"] == kind)


async def until(condition, timeout: float = 2.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not condition():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("condition not reached in time")
        await asyncio.sleep(0.01)


@pytest.fixture
async def rig() -> AsyncIterator[Rig]:
    rig = Rig(inputs=(CSCTEK_MIC, FIFINE))
    yield rig
    await rig.manager.close()


class TestDeviceManager:
    async def test_a_selected_source_feeds_its_lane(self, rig: Rig) -> None:
        await rig.manager.select("mic", FIFINE)
        await until(lambda: rig.sink.frames["mic"] == 5)
        assert rig.sink.events == [("open", "mic")]
        lanes = rig.last("devices")["lanes"]
        assert lanes["mic"] == {"selected": FIFINE, "source": FIFINE, "status": "ok"}

    async def test_a_source_that_ends_is_reopened_not_abandoned(self, rig: Rig) -> None:
        # 2026-11-23: the Bluetooth headset dropped, parec ended, and the far
        # lane stayed dead for eight minutes with nothing said anywhere.
        rig.behaviour[FIFINE] = "end"
        await rig.manager.select("mic", FIFINE)
        await until(lambda: rig.opened.count(FIFINE) >= 3)
        assert rig.sink.events == [("open", "mic")]  # the lane itself stays up
        statuses = [e["lanes"]["mic"]["status"] for e in rig.published if e["type"] == "devices"]
        assert "retrying" in statuses

    async def test_a_stream_the_server_moved_is_reopened_on_its_own_source(
        self, rig: Rig
    ) -> None:
        # 2026-12-02: the fifine was unplugged and plugged back mid-call.
        # PulseAudio moved parec's stream to the CSCTEK input and left it
        # there; parec never ended, so nothing was reopened.
        await rig.manager.select("mic", FIFINE)
        await until(lambda: rig.sink.frames["mic"] == 5)
        first = rig.sources[FIFINE][0]
        rig.pactl["captures"] = {first.pid: CSCTEK_MIC}
        await until(lambda: len(rig.sources[FIFINE]) == 2)
        assert first.closed.is_set()
        assert rig.sink.events == [("open", "mic")]  # the lane itself stays up

    async def test_a_stream_on_its_own_source_is_left_alone(self, rig: Rig) -> None:
        await rig.manager.select("mic", FIFINE)
        await until(lambda: rig.sink.frames["mic"] == 5)
        rig.pactl["captures"] = {rig.sources[FIFINE][0].pid: FIFINE}
        await asyncio.sleep(0.3)
        assert rig.opened.count(FIFINE) == 1

    async def test_a_device_that_returns_is_reopened_without_waiting_out_the_backoff(
        self, rig: Rig
    ) -> None:
        rig.manager.reopen_delay_s = 30.0
        rig.pactl["inputs"] = (CSCTEK_MIC,)  # unplugged: parec cannot open it
        rig.behaviour[FIFINE] = "raise"
        await rig.manager.select("mic", FIFINE, must_exist=False)
        await until(lambda: rig.manager.lane_status("mic") == "retrying")
        rig.behaviour[FIFINE] = "block"
        rig.pactl["inputs"] = (CSCTEK_MIC, FIFINE)  # plugged back
        await until(lambda: rig.opened.count(FIFINE) == 2)
        await until(lambda: rig.manager.lane_status("mic") == "ok")

    async def test_changing_source_mid_call_closes_the_old_one(self, rig: Rig) -> None:
        await rig.manager.select("mic", CSCTEK_MIC)
        await until(lambda: rig.sink.frames["mic"] == 5)
        await rig.manager.select("mic", FIFINE)
        assert rig.sources[CSCTEK_MIC][0].closed.is_set()
        assert rig.sink.events == [("open", "mic"), ("close", "mic"), ("open", "mic")]
        await until(lambda: rig.sink.frames["mic"] == 10)

    async def test_an_unknown_source_is_refused(self, rig: Rig) -> None:
        with pytest.raises(DeviceError):
            await rig.manager.select("mic", "nope")
        with pytest.raises(DeviceError):
            await rig.manager.select("mic", "auto")

    async def test_auto_far_follows_the_call_to_another_sink(self) -> None:
        rig = Rig(sinks=(CSCTEK_SINK, BT_SINK), chrome_on=BT_SINK)
        try:
            await rig.manager.select("far", "auto")
            assert rig.manager.active["far"] == f"{BT_SINK}.monitor"
            # The headset drops; Chrome moves to the speakers.
            rig.pactl["sinks"] = (CSCTEK_SINK,)
            rig.pactl["chrome_on"] = CSCTEK_SINK
            await until(lambda: rig.manager.active["far"] == f"{CSCTEK_SINK}.monitor")
            assert rig.sink.events == [("open", "far"), ("close", "far"), ("open", "far")]
        finally:
            await rig.manager.close()

    async def test_a_lane_held_by_a_capture_client_is_busy_then_taken(
        self, rig: Rig
    ) -> None:
        rig.sink.busy.add("mic")
        await rig.manager.select("mic", FIFINE)
        assert rig.manager.lane_status("mic") == "busy"
        assert FIFINE not in rig.opened
        rig.sink.busy.clear()
        await rig.manager.lane_released("mic")
        assert rig.manager.lane_status("mic") == "ok"

    async def test_the_panel_meters_every_source_and_only_while_open(
        self, rig: Rig
    ) -> None:
        watcher = object()
        await rig.manager.watch(watcher)
        everything = {s["name"] for s in rig.last("devices")["sources"]}
        await until(lambda: set(rig.last("levels")["levels"]) == everything
                    if any(e["type"] == "levels" for e in rig.published) else False)
        await rig.manager.select("mic", FIFINE)
        await rig.manager.unwatch(watcher)
        # Only the lane's source stays open.
        assert set(rig.manager._readers) == {FIFINE}
        for name, opened in rig.sources.items():
            if name != FIFINE:
                assert all(s.closed.is_set() for s in opened), name

    async def test_a_microphone_of_zeros_shows_a_fault_in_the_levels(
        self, rig: Rig
    ) -> None:
        class Zeros(FakeSource):
            # Paced: a real source delivers in real time, and a burst larger
            # than the reader's queue is trimmed to its newest second.
            def frames(self) -> Iterator[bytes]:
                for _ in range(150):
                    time.sleep(0.001)
                    yield frame(0)
                self.closed.wait(5)

        def zeros(name: str) -> FakeSource:
            rig.opened.append(name)
            return Zeros([])

        rig.manager.open_source = zeros
        await rig.manager.select("mic", CSCTEK_MIC)
        await until(
            lambda: any(
                e["type"] == "levels" and e["levels"].get(CSCTEK_MIC, {}).get("fault") == "zeros"
                for e in rig.published
            )
        )

    async def test_the_recommendation_is_resent_once_measured(self, rig: Rig) -> None:
        # Found on the real machine: the first `devices` said "unmeasured" and
        # nothing ever corrected it.
        await rig.manager.watch(object())
        assert rig.last("devices")["recommended"]["mic"]["reason"] == "unmeasured"
        await until(
            lambda: rig.last("devices")["recommended"]["mic"]["reason"] == "default_source"
        )

    async def test_closing_releases_everything(self, rig: Rig) -> None:
        await rig.manager.select("mic", FIFINE)
        await rig.manager.close()
        assert rig.sink.events[-1] == ("close", "mic")
        assert all(s.closed.is_set() for s in rig.sources[FIFINE])


class Voice(FakeSource):
    """An input that is quiet, then loud while ``speaking`` is set."""

    def __init__(self, speaking: threading.Event, *, quiet: int, loud: int) -> None:
        super().__init__([])
        self.speaking = speaking
        self.quiet = quiet
        self.loud = loud

    def frames(self) -> Iterator[bytes]:
        while not self.closed.is_set():
            time.sleep(0.002)
            yield frame(self.loud if self.speaking.is_set() else self.quiet)


class TestSpeechProbe:
    """"Speak for 3 s": the input whose level rises is the microphone.

    2026-11-23: the default input (the CSCTEK) gave zeros and the fifine sat
    unused. A level bar shows which input moves, but only if the user knows
    to look at all of them; the probe looks for them.
    """

    @staticmethod
    def rig_with(levels: dict[str, tuple[int, int]]) -> tuple[Rig, threading.Event]:
        rig = Rig(inputs=tuple(levels))
        rig.manager.probe_s = 0.3
        speaking = threading.Event()

        def open_source(name: str) -> FakeSource:
            rig.opened.append(name)
            quiet, loud = levels.get(name, (0, 0))
            if name.endswith(".monitor"):
                return FakeSource([], then="block")
            return Voice(speaking, quiet=quiet, loud=loud)

        rig.manager.open_source = open_source
        return rig, speaking

    async def test_the_input_that_rises_is_recommended(self) -> None:
        # The CSCTEK hums louder than the fifine at rest, but does not rise.
        rig, speaking = self.rig_with({CSCTEK_MIC: (3000, 3000), FIFINE: (30, 8000)})
        try:
            await rig.manager.probe()
            assert rig.last("devices")["probe"] == {"state": "listening", "seconds": 0.3}
            await asyncio.sleep(0.05)
            speaking.set()
            await until(lambda: rig.last("devices")["probe"]["state"] != "listening")
            event = rig.last("devices")
            assert event["probe"] == {"state": "heard", "source": FIFINE}
            assert event["recommended"]["mic"] == {"source": FIFINE, "reason": "speech"}
            # The probe metered every input; nothing is left open after it.
            assert rig.manager._readers == {}
        finally:
            await rig.manager.close()

    async def test_nobody_heard_says_so(self) -> None:
        rig, _ = self.rig_with({CSCTEK_MIC: (30, 30), FIFINE: (30, 30)})
        try:
            await rig.manager.probe()
            await until(lambda: rig.last("devices")["probe"]["state"] != "listening")
            event = rig.last("devices")
            assert event["probe"] == {"state": "silent"}
            assert event["recommended"]["mic"]["reason"] != "speech"
        finally:
            await rig.manager.close()

    async def test_a_heard_source_that_goes_away_is_no_longer_recommended(self) -> None:
        rig, speaking = self.rig_with({CSCTEK_MIC: (30, 30), FIFINE: (30, 8000)})
        try:
            # The panel is open, so the quiet level before the probe is known
            # and a user who speaks through all of it still shows a rise.
            await rig.manager.watch(object())
            await until(lambda: FIFINE in rig.manager._last_levels)
            speaking.set()
            await rig.manager.probe()
            await until(lambda: rig.last("devices")["probe"]["state"] == "heard")
            rig.pactl["inputs"] = (CSCTEK_MIC,)
            await rig.manager.refresh()
            assert rig.manager.recommendation("mic").reason != "speech"
        finally:
            await rig.manager.close()


class TestRemember:
    """The last choice made in the console survives a restart of the core."""

    async def test_a_console_choice_is_restored_on_start(self, tmp_path) -> None:
        path = tmp_path / "state" / "devices.json"
        rig = Rig(inputs=(CSCTEK_MIC, FIFINE))
        rig.manager.remember = path
        await rig.manager.select("mic", FIFINE)
        await rig.manager.select("far", "auto")
        await rig.manager.close()
        assert json.loads(path.read_text()) == {"mic": FIFINE, "far": "auto"}

        again = Rig(inputs=(CSCTEK_MIC, FIFINE))
        again.manager.remember = path
        try:
            await again.manager.start()
            assert again.manager.selected == {"mic": FIFINE, "far": "auto"}
        finally:
            await again.manager.close()
        # Closing the core is not a choice: what was chosen is still there.
        assert json.loads(path.read_text()) == {"mic": FIFINE, "far": "auto"}

    async def test_the_config_wins_over_what_was_remembered(self, tmp_path) -> None:
        path = tmp_path / "devices.json"
        path.write_text(json.dumps({"mic": FIFINE, "far": "auto"}))
        rig = Rig(inputs=(CSCTEK_MIC, FIFINE))
        rig.manager.remember = path
        rig.manager.initial = {"mic": CSCTEK_MIC}
        try:
            await rig.manager.start()
            assert rig.manager.selected == {"mic": CSCTEK_MIC, "far": "auto"}
        finally:
            await rig.manager.close()

    async def test_an_unreadable_file_is_ignored(self, tmp_path) -> None:
        path = tmp_path / "devices.json"
        path.write_text("{not json")
        rig = Rig(inputs=(CSCTEK_MIC,))
        rig.manager.remember = path
        try:
            await rig.manager.start()
            assert rig.manager.selected == {"mic": None, "far": None}
        finally:
            await rig.manager.close()


class TestProtocol:
    def test_select_parses(self) -> None:
        command = p.parse_console_command(
            json.dumps({"type": "devices.select", "lane": "far", "source": "auto"})
        )
        assert command == p.DevicesSelect(lane="far", source="auto")
        command = p.parse_console_command(
            json.dumps({"type": "devices.select", "lane": "mic", "source": None})
        )
        assert command == p.DevicesSelect(lane="mic", source=None)

    def test_probe_parses(self) -> None:
        command = p.parse_console_command(json.dumps({"type": "devices.probe", "lane": "mic"}))
        assert command == p.DevicesProbe(lane="mic")

    @pytest.mark.parametrize(
        "raw",
        [
            {"type": "devices.select", "lane": "mic", "source": "auto"},
            {"type": "devices.select", "lane": "mic", "source": ""},
            {"type": "devices.select", "lane": "mic", "source": 3},
            {"type": "devices.select", "lane": "mic"},
            {"type": "devices.select", "lane": "both", "source": "x"},
            {"type": "devices.open", "extra": 1},
            {"type": "devices.probe", "lane": "far"},
            {"type": "devices.probe"},
        ],
    )
    def test_bad_commands_are_refused(self, raw: dict) -> None:
        with pytest.raises(p.MalformedMessage):
            p.parse_console_command(json.dumps(raw))


class TestCoreIntegration:
    @pytest.fixture
    async def setup(self) -> AsyncIterator[tuple[Core, Rig, str]]:
        core = Core(
            profiles=ProfileStore(FIXTURES),
            recognizer=ScriptedRecognizer(
                script=[ScriptedUtterance(lane="mic", text="Hola desde el fifine.", frames=4)]
            ),
            generator=CannedHintGenerator(),
            token=TOKEN,
        )
        rig = Rig(inputs=(CSCTEK_MIC, FIFINE))
        rig.sink = core
        rig.manager.sink = core

        async def publish(message: str) -> None:
            rig.published.append(json.loads(message))
            await core.broadcast(message)

        rig.manager.publish = publish
        core.devices = rig.manager
        async with serve_core(core, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            yield core, rig, f"ws://127.0.0.1:{port}"
            await rig.manager.close()

    async def test_a_console_picks_the_microphone_and_the_call_hears_it(
        self, setup: tuple[Core, Rig, str]
    ) -> None:
        core, rig, url = setup
        console = await open_console(url)
        await go_live(console, "es-business-industrial", "es", "business")
        await console.send(
            json.dumps({"type": "devices.select", "lane": "mic", "source": FIFINE})
        )
        state = await await_phase(console, "live")
        assert state["lanes"]["mic"] == "up"
        final = await drain(console, "transcript.final", limit=80)
        assert final["lane"] == "mic" and final["text"] == "Hola desde el fifine."
        await console.close()

    async def test_without_local_devices_select_is_an_error(self) -> None:
        core = Core(
            profiles=ProfileStore(FIXTURES),
            recognizer=ScriptedRecognizer(script=[]),
            generator=CannedHintGenerator(),
            token=TOKEN,
        )
        async with serve_core(core, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            console = await open_console(f"ws://127.0.0.1:{port}")
            await console.send(json.dumps({"type": "devices.open"}))
            error = await drain(console, "error")
            assert error["code"] == "device_error"
            await console.close()

    async def test_a_console_asks_for_a_speech_probe(
        self, setup: tuple[Core, Rig, str]
    ) -> None:
        _, rig, url = setup
        rig.manager.probe_s = 0.1
        console = await open_console(url)
        await console.send(json.dumps({"type": "devices.probe", "lane": "mic"}))
        event = await drain(console, "devices")  # the one sent on connecting
        while event["probe"] is None:
            event = await drain(console, "devices")
        assert event["probe"]["state"] == "listening"
        await until(lambda: rig.last("devices")["probe"]["state"] != "listening")
        await console.close()

    async def test_a_capture_client_keeps_its_lane(
        self, setup: tuple[Core, Rig, str]
    ) -> None:
        core, rig, url = setup
        capture = await websockets.connect(f"{url}/capture?token={TOKEN}")
        await capture.send(
            p.Hello(session_id="s", lane="mic", client="test").to_json()
        )
        assert json.loads(await capture.recv())["type"] == "ready"
        await rig.manager.select("mic", FIFINE)
        assert rig.manager.lane_status("mic") == "busy"
        await capture.close()
        await until(lambda: rig.manager.lane_status("mic") == "ok")


def test_inventory_equality_detects_a_change() -> None:
    # The ticker republishes the device list only when it changed.
    a = Inventory(sources=(Source("x", "x", "input"),))
    assert a == Inventory(sources=(Source("x", "x", "input"),))
    assert a != Inventory()


class BroadcastingCore(FakeCore):
    async def broadcast(self, message: str) -> None:
        pass


class TestConfig:
    @pytest.fixture(autouse=True)
    def pulse(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("core.main.pulse_available", lambda: True)

    def test_remembering_is_on_by_default_under_xdg_state(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path
    ) -> None:
        from core.main import build_devices

        monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
        manager = build_devices({}, BroadcastingCore())  # type: ignore[arg-type]
        assert manager.remember == tmp_path / "susurro" / "devices.json"

    def test_remembering_can_be_moved_or_turned_off(self, tmp_path) -> None:
        from core.main import build_devices

        core = BroadcastingCore()
        moved = build_devices({"remember": str(tmp_path / "d.json")}, core)  # type: ignore[arg-type]
        assert moved.remember == tmp_path / "d.json"
        assert build_devices({"remember": False}, core).remember is None  # type: ignore[arg-type]
