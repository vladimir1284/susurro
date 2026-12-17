"""Command line entry point for the capture client."""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from capture.backends.base import AudioSource, SourceError
from capture.backends.file import WavSource
from capture.client import stream_session
from core.protocol import Lane


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="susurro-capture",
        description="Capture two audio lanes and stream them to a Susurro core.",
    )
    parser.add_argument("--core", default="ws://localhost:8723", help="core WebSocket URL")
    parser.add_argument("--token", default="", help="shared token for the core")
    parser.add_argument("--session-id", default="", help="defaults to a UTC timestamp")
    parser.add_argument("--mic", help="device or node for the microphone lane")
    parser.add_argument(
        "--far", help="device or node for the far lane (the system output monitor)"
    )
    parser.add_argument("--replay-mic", type=Path, help="replay a WAV on the mic lane")
    parser.add_argument("--replay-far", type=Path, help="replay a WAV on the far lane")
    parser.add_argument(
        "--speed",
        type=float,
        default=1.0,
        help="replay speed; 1.0 is real time, 0 is as fast as possible",
    )
    parser.add_argument(
        "--backend",
        choices=["auto", "pulse", "pipewire", "coreaudio"],
        default="auto",
        help="audio server to capture from; auto uses coreaudio on macOS, and "
        "elsewhere PulseAudio (or PipeWire's PulseAudio layer) when it answers, "
        "otherwise PipeWire",
    )
    parser.add_argument(
        "--list-devices", action="store_true", help="print available audio nodes and exit"
    )
    parser.add_argument(
        "--no-reconnect",
        action="store_true",
        help="exit when a lane drops instead of reconnecting",
    )
    parser.add_argument("-v", "--verbose", action="store_true")
    return parser


def resolve_backend(choice: str) -> str:
    """``auto`` becomes ``pulse`` when a PulseAudio-compatible server answers.

    PulseAudio is asked first because it is what holds the devices on most
    desktops, and PipeWire's compatibility layer answers the same questions.
    The native PipeWire backend is the fallback, not the default: it has the
    least mileage.
    """
    if choice != "auto":
        return choice
    if sys.platform == "darwin":
        return "coreaudio"
    from capture.backends import pulse

    return "pulse" if pulse.available() else "pipewire"


def device_source_class(choice: str) -> type:
    backend = resolve_backend(choice)
    if backend == "coreaudio":
        from capture.backends.coreaudio import CoreAudioSource

        return CoreAudioSource
    if backend == "pulse":
        from capture.backends.pulse import PulseSource

        return PulseSource
    from capture.backends.pipewire import PipeWireSource

    return PipeWireSource


def build_sources(args: argparse.Namespace) -> dict[Lane, AudioSource]:
    return {lane: factory() for lane, factory in build_factories(args).items()}


def build_factories(args: argparse.Namespace) -> dict[Lane, Callable[[], AudioSource]]:
    """One factory per lane.

    Factories rather than instances because a reconnecting lane needs a fresh
    source each attempt: a closed file or a terminated subprocess cannot be
    reopened.
    """
    sources: dict[Lane, Callable[[], AudioSource]] = {}
    if args.replay_mic:
        sources["mic"] = lambda: WavSource(args.replay_mic, speed=args.speed)
    if args.replay_far:
        sources["far"] = lambda: WavSource(args.replay_far, speed=args.speed)
    if sources:
        return sources

    source_class = device_source_class(args.backend)

    if args.mic:
        sources["mic"] = lambda: source_class(args.mic, label="mic")
    if args.far:
        sources["far"] = lambda: source_class(args.far, label="far")
    if not sources:
        raise SourceError(
            "nothing to capture: pass --mic/--far for devices, or "
            "--replay-mic/--replay-far for files. Use --list-devices to see "
            "what is available."
        )
    return sources


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(name)s %(message)s",
    )

    if args.list_devices:
        try:
            backend = resolve_backend(args.backend)
            if backend == "coreaudio":
                from capture.backends.coreaudio import list_devices
            elif backend == "pulse":
                from capture.backends.pulse import list_devices
            else:
                from capture.backends.pipewire import list_devices
            print(list_devices())
        except SourceError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        return 0

    session_id = args.session_id or datetime.now(UTC).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    try:
        reconnect = not args.no_reconnect
        sources = build_factories(args) if reconnect else build_sources(args)
        sent = asyncio.run(
            stream_session(
                args.core, args.token, session_id, sources, reconnect=reconnect
            )
        )
    except SourceError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130
    for lane, frames in sent.items():
        print(f"{lane}: {frames} frames sent")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
