"""PulseAudio capture for Linux, through ``parec``.

Works on PulseAudio and on PipeWire's PulseAudio compatibility layer, so it
covers the audio servers a desktop Linux actually runs. It exists beside the
PipeWire backend because a machine can have the PipeWire daemon installed and
idle while PulseAudio owns every device -- which is the machine this was written
for.

As with the PipeWire backend, the conversion to 16 kHz mono is the audio
server's job (``parec`` asks for it), not something done in Python.

Two lanes, two kinds of source name:

``mic``
    An input source, e.g. ``alsa_input.usb-...``.
``far``
    The *monitor* of the sink the meeting plays through, e.g.
    ``alsa_output.usb-....monitor``. ``@DEFAULT_MONITOR@`` means the monitor of
    whatever the default sink is.

A monitor of an idle sink produces **no data at all**: the server suspends the
sink and the stream goes quiet until something plays. Voice activity detection
needs to see silence to end a turn, so a lane that goes quiet is padded with
silence at wall-clock pace rather than left to stall.
"""

from __future__ import annotations

import shutil
import subprocess

from capture.backends.base import SourceError
from capture.backends.pipe import PipeSource
from core.protocol import FRAME_MS, SAMPLE_RATE


class PulseSource(PipeSource):
    program = "parec"

    def __init__(self, source: str, *, label: str = ""):
        if shutil.which("parec") is None:
            raise SourceError(
                "parec not found. Install pulseaudio-utils "
                "(Debian/Ubuntu: `apt install pulseaudio-utils`)."
            )
        super().__init__(label=label or source)
        self.source = source

    @property
    def description(self) -> str:
        return f"pulse:{self.label}"

    def command(self) -> list[str]:
        return [
            "parec",
            f"--device={self.source}",
            "--format=s16le",
            f"--rate={SAMPLE_RATE}",
            "--channels=1",
            "--raw",
            f"--latency-msec={FRAME_MS}",
        ]


def available() -> bool:
    """Whether a PulseAudio-compatible server answers.

    Asked of the server rather than inferred from installed packages: the
    PipeWire daemon can be installed, running and empty, and ``pactl`` is what
    tells that apart from one that holds the devices.
    """
    if shutil.which("pactl") is None or shutil.which("parec") is None:
        return False
    try:
        result = subprocess.run(
            ["pactl", "info"], capture_output=True, timeout=3, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def list_devices() -> str:
    """Print what the server offers, so `--mic` and `--far` can be filled in."""
    if shutil.which("pactl") is None:
        raise SourceError(
            "pactl not found. Install pulseaudio-utils (Debian/Ubuntu: "
            "`apt install pulseaudio-utils`)."
        )
    result = subprocess.run(
        ["pactl", "list", "short", "sources"], capture_output=True, text=True
    )
    if result.returncode != 0:
        raise SourceError(f"pactl failed: {result.stderr.strip()}")
    lines = ["Sources (pass one as --mic or --far; monitors suit the far lane):"]
    lines += [f"  {line.split(chr(9))[1]}" for line in result.stdout.splitlines() if "\t" in line]
    lines.append("  @DEFAULT_MONITOR@   (monitor of the default sink)")
    return "\n".join(lines)
