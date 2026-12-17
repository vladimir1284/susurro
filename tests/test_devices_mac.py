"""The macOS inventory, mapped onto the model the device manager already uses.

The listings are written by hand in the shape ``susurro-mac-audio list``
prints; the bundle ids are those the helper reported on a Mac mini running
macOS 26.3, plus Chrome's, which is an assumption until a call is captured.
"""

from __future__ import annotations

import json
import sys
from typing import Any

from core.devices import AUTO, DeviceManager, recommend_far, recommend_mic
from core.devices_mac import SYSTEM, mac_source, parse_mac_inventory, read_mac_inventory
from tests.test_devices import BroadcastingCore, FakeCore, FakeSource, frame, until


def listing(*, chrome: bool | None = None, zoom: bool | None = None) -> dict[str, Any]:
    processes = [{"pid": 558, "bundle": "com.apple.audiomxd", "playing": False}]
    if chrome is not None:
        processes.append({"pid": 900, "bundle": "com.google.Chrome.helper", "playing": chrome})
    if zoom is not None:
        processes.append({"pid": 901, "bundle": "us.zoom.xos", "playing": zoom})
    return {
        "inputs": [
            {"uid": "BuiltInMicrophoneDevice", "name": "MacBook Pro Microphone", "default": True},
            {"uid": "AppleUSBAudioEngine:fifine", "name": "fifine Microphone", "default": False},
        ],
        "output": {"uid": "BuiltInSpeakerDevice", "name": "MacBook Pro Speakers"},
        "processes": processes,
    }


class TestInventory:
    def test_inputs_are_mic_sources_and_the_default_is_known(self) -> None:
        inventory = parse_mac_inventory(listing())

        inputs = [s for s in inventory.sources if s.kind == "input"]
        assert [s.name for s in inputs] == [
            "mic:BuiltInMicrophoneDevice",
            "mic:AppleUSBAudioEngine:fifine",
        ]
        assert inventory.default_source == "mic:BuiltInMicrophoneDevice"
        assert recommend_mic(inventory, {}).source == "mic:BuiltInMicrophoneDevice"

    def test_the_system_tap_is_always_there_and_is_the_default(self) -> None:
        inventory = parse_mac_inventory({"inputs": [], "processes": []})

        system = inventory.get(SYSTEM)
        assert system is not None and system.kind == "monitor"
        assert recommend_far(inventory).source == SYSTEM
        assert recommend_far(inventory).reason == "default_sink"

    def test_a_playing_call_app_is_what_the_far_lane_follows(self) -> None:
        inventory = parse_mac_inventory(listing(chrome=True))

        assert inventory.apps_on(inventory.get("tap:app:chrome")) == ("chrome",)
        assert inventory.apps_on(inventory.get(SYSTEM)) == ()
        assert recommend_far(inventory).to_dict() == {
            "source": "tap:app:chrome",
            "reason": "call_app",
        }

    def test_a_call_app_that_is_quiet_is_offered_but_not_followed(self) -> None:
        inventory = parse_mac_inventory(listing(chrome=False))

        assert inventory.get("tap:app:chrome") is not None
        assert recommend_far(inventory).source == SYSTEM

    def test_two_call_apps_playing_fall_back_to_everything(self) -> None:
        # Which one is the call cannot be told; the system tap hears both.
        inventory = parse_mac_inventory(listing(chrome=True, zoom=True))

        assert recommend_far(inventory).source == SYSTEM


def test_the_core_reads_the_inventory_through_the_helper(tmp_path, monkeypatch) -> None:
    script = tmp_path / "susurro-mac-audio"
    (tmp_path / "list.json").write_text(json.dumps(listing(chrome=True)))
    script.write_text(f"#!/bin/sh\ncat {tmp_path / 'list.json'}\n")
    script.chmod(0o755)
    monkeypatch.setenv("SUSURRO_MAC_AUDIO", str(script))

    assert recommend_far(read_mac_inventory()).source == "tap:app:chrome"


class TestAuto:
    async def test_the_far_lane_follows_the_call_and_falls_back(self) -> None:
        state = {"listing": listing(chrome=False)}
        opened: list[str] = []

        def open_source(name: str) -> FakeSource:
            opened.append(name)
            return FakeSource([frame()] * 3, then="block")

        async def publish(message: str) -> None:
            pass

        manager = DeviceManager(
            sink=FakeCore(), publish=publish, open_source=open_source,
            inventory_reader=lambda: parse_mac_inventory(state["listing"]),
            levels_interval_s=0.02, inventory_interval_s=0.05, reopen_delay_s=0.01,
        )
        try:
            await manager.select("far", AUTO)
            assert manager.active["far"] == SYSTEM

            state["listing"] = listing(chrome=True)
            await until(lambda: manager.active["far"] == "tap:app:chrome")

            state["listing"] = listing(chrome=False)
            await until(lambda: manager.active["far"] == SYSTEM)
            assert opened == [SYSTEM, "tap:app:chrome", SYSTEM]
        finally:
            await manager.close()


class TestConfig:
    def test_macos_uses_the_helper_when_it_is_built(self, monkeypatch) -> None:
        from core.main import build_devices

        monkeypatch.setattr("core.main.pulse_available", lambda: False)
        monkeypatch.setattr("core.main.mac_available", lambda: True)
        monkeypatch.setattr(sys, "platform", "darwin")

        manager = build_devices({"remember": False}, BroadcastingCore())  # type: ignore[arg-type]

        assert manager is not None
        assert manager.open_source is mac_source
        assert manager.inventory_reader is read_mac_inventory

    def test_macos_without_the_helper_leaves_capture_to_the_client(self, monkeypatch) -> None:
        from core.main import build_devices

        monkeypatch.setattr("core.main.pulse_available", lambda: False)
        monkeypatch.setattr("core.main.mac_available", lambda: False)
        monkeypatch.setattr(sys, "platform", "darwin")

        assert build_devices({}, BroadcastingCore()) is None  # type: ignore[arg-type]

