"""The macOS backend, against a stand-in ``susurro-mac-audio``.

No Mac is needed: the helper is replaced by a shell script that records its
arguments and emits chosen bytes, or fails. What is under test is the mapping
from source names to helper arguments and the error path; the framing is
:class:`~capture.backends.pipe.PipeSource`'s, tested through PulseSource.
"""

from __future__ import annotations

import json
import stat
import sys
from pathlib import Path

import pytest

from capture.backends import coreaudio
from capture.backends.base import SourceError
from capture.backends.coreaudio import CoreAudioSource, command_for, group_taps
from capture.codec import FRAME_BYTES
from capture.main import resolve_backend


def fake_helper(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: str) -> Path:
    script = tmp_path / "susurro-mac-audio"
    script.write_text(f'#!/bin/sh\necho "$@" > {tmp_path / "args"}\n' + body)
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("SUSURRO_MAC_AUDIO", str(script))
    return tmp_path / "args"


@pytest.mark.parametrize(
    ("name", "args"),
    [
        ("mic:BuiltInMicrophoneDevice", ["mic", "BuiltInMicrophoneDevice"]),
        ("mic:default", ["mic", "default"]),
        # A UID can itself contain colons (Bluetooth addresses do).
        ("mic:00-11:22:33-input", ["mic", "00-11:22:33-input"]),
        ("tap:system", ["tap", "--system"]),
        ("tap:app:chrome", ["tap", "--bundle", "com.google.Chrome"]),
        (
            "tap:app:safari",
            ["tap", "--bundle", "com.apple.Safari", "--bundle", "com.apple.WebKit"],
        ),
        ("tap:bundle:com.spotify.client", ["tap", "--bundle", "com.spotify.client"]),
        ("tap:pid:4242", ["tap", "--pid", "4242"]),
    ],
)
def test_source_names_become_helper_arguments(name: str, args: list[str]) -> None:
    assert command_for(name) == args


@pytest.mark.parametrize(
    "name", ["", "mic:", "tap:", "tap:app:winamp", "tap:pid:abc", "alsa_input.usb"]
)
def test_a_name_that_is_no_mac_source_is_refused(name: str) -> None:
    with pytest.raises(SourceError, match="not a macOS source name"):
        command_for(name)


def test_the_helper_streams_frames_for_the_named_source(tmp_path, monkeypatch) -> None:
    payload = bytes(range(256)) * (FRAME_BYTES * 2 // 256 + 1)
    payload = payload[: FRAME_BYTES * 2]
    (tmp_path / "data").write_bytes(payload)
    args = fake_helper(tmp_path, monkeypatch, f"cat {tmp_path / 'data'}\n")

    frames = list(CoreAudioSource("tap:app:zoom").frames())

    assert frames == [payload[:FRAME_BYTES], payload[FRAME_BYTES:]]
    assert args.read_text().split() == ["tap", "--bundle", "us.zoom.xos"]


def test_a_changed_device_ends_the_source_with_the_helpers_reason(
    tmp_path, monkeypatch
) -> None:
    # Exit 75: the output switched under the tap. The lane reopens on an error.
    fake_helper(tmp_path, monkeypatch, "echo 'default output changed' >&2\nexit 75\n")

    with pytest.raises(SourceError, match="exited 75: default output changed"):
        list(CoreAudioSource("tap:system").frames())


def test_a_missing_helper_says_how_to_build_it(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("SUSURRO_MAC_AUDIO", str(tmp_path / "nowhere"))
    with pytest.raises(SourceError, match="tools/macos/build.sh"):
        CoreAudioSource("tap:system")


def test_list_devices_offers_inputs_and_taps(tmp_path, monkeypatch) -> None:
    listing = {
        "inputs": [{"uid": "BuiltInMic", "name": "MacBook Microphone", "default": True}],
        "output": {"uid": "BuiltInSpeakerDevice", "name": "Speakers"},
        "processes": [
            {"pid": 10, "bundle": "com.google.Chrome.helper", "playing": True},
        ],
    }
    (tmp_path / "list.json").write_text(json.dumps(listing))
    fake_helper(tmp_path, monkeypatch, f"cat {tmp_path / 'list.json'}\n")

    text = coreaudio.list_devices()

    assert "mic:BuiltInMic   MacBook Microphone  (default)" in text
    assert "tap:system" in text
    assert "tap:app:chrome   (playing)" in text


def test_taps_group_an_apps_processes_and_skip_what_cannot_be_named() -> None:
    taps = group_taps(
        [
            {"pid": 1, "bundle": "com.google.Chrome.helper", "playing": False},
            {"pid": 2, "bundle": "com.google.Chrome.helper.renderer", "playing": True},
            {"pid": 3, "bundle": "us.zoom.xos", "playing": False},
            {"pid": 4, "bundle": "com.spotify.client", "playing": True},
            {"pid": 5, "bundle": "com.apple.controlcenter", "playing": False},
            {"pid": 6, "bundle": "", "playing": True},  # afplay
            {"pid": 7, "bundle": "dev.susurro.mac-audio", "playing": True},
        ]
    )

    assert taps == {
        "tap:app:chrome": True,
        # A call app is offered before it plays, so it can be chosen early.
        "tap:app:zoom": False,
        "tap:bundle:com.spotify.client": True,
    }


def test_auto_means_coreaudio_on_macos(monkeypatch) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    assert resolve_backend("auto") == "coreaudio"
