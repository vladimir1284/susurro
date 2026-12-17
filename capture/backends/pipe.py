"""A source read from a subprocess that writes 16 kHz mono s16le to stdout.

``parec`` on Linux and ``susurro-mac-audio`` on macOS both do this, so the
reading lives here once: whole frames out of whatever chunking the pipe uses,
silence at clock pace while the process says nothing, and the process's own
stderr in the error when it fails.

A device that produces no data at all is normal, not a fault: PulseAudio
suspends an idle sink, and its monitor goes quiet until something plays. Voice
activity detection needs to see silence to end a turn, so a quiet stream is
padded with silence rather than left to stall.
"""

from __future__ import annotations

import os
import select
import subprocess
import time
from collections.abc import Iterator

from capture.backends.base import SourceError
from capture.codec import FRAME_BYTES
from core.protocol import FRAME_MS

FRAME_S = FRAME_MS / 1000

#: How long a stream may say nothing before silence is substituted. Longer than
#: a frame so ordinary scheduling jitter never injects a gap into live audio.
STALL_S = 3 * FRAME_S

SILENCE = bytes(FRAME_BYTES)


class PipeSource:
    """Subclasses say which command to run and how to describe themselves."""

    #: A device: ending is a failure to recover from, not the end of the lane.
    live = True

    #: Names the program in errors.
    program = "capture process"

    def __init__(self, *, label: str = ""):
        self.label = label
        self._process: subprocess.Popen[bytes] | None = None

    def command(self) -> list[str]:
        raise NotImplementedError

    @property
    def pid(self) -> int | None:
        """The capture process, by which the audio server names its stream."""
        return self._process.pid if self._process is not None else None

    @property
    def description(self) -> str:
        return self.label

    def frames(self) -> Iterator[bytes]:
        self._process = subprocess.Popen(
            self.command(), stdout=subprocess.PIPE, stderr=subprocess.PIPE
        )
        stdout = self._process.stdout
        assert stdout is not None
        fd = stdout.fileno()
        pending = bytearray()
        #: Wall-clock time the frames yielded so far account for. Real audio
        #: advances it by what it carries; a stall is filled with silence up to
        #: the present, so the lane's timeline tracks the clock either way.
        covered = time.monotonic()
        while True:
            ready, _, _ = select.select([fd], [], [], STALL_S)
            if ready:
                chunk = os.read(fd, FRAME_BYTES * 8)
                if not chunk:
                    break
                pending.extend(chunk)
                while len(pending) >= FRAME_BYTES:
                    yield bytes(pending[:FRAME_BYTES])
                    del pending[:FRAME_BYTES]
                    covered += FRAME_S
            elif self._process.poll() is not None:
                break
            else:
                now = time.monotonic()
                while covered + FRAME_S <= now:
                    yield SILENCE
                    covered += FRAME_S
        self._raise_if_failed()

    def _raise_if_failed(self) -> None:
        process = self._process
        if process is None:
            return
        process.wait(timeout=2)
        if process.returncode not in (0, None):
            stderr = (process.stderr.read() if process.stderr else b"").decode(
                errors="replace"
            )
            raise SourceError(
                f"{self.program} exited {process.returncode}: {stderr.strip()}"
            )

    def close(self) -> None:
        if self._process and self._process.poll() is None:
            self._process.terminate()
