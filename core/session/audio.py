"""A session's audio, written on the session clock, and read back as one file.

Until this existed the core kept no audio. The first real meeting reviewed
afterwards (2026-11-30) was recorded on the side with ``parec``, and lining that
audio up with the transcript meant guessing the offset between two clocks
(171.2 s that time). Here each frame is written at the place its timestamp
says, on the same timeline as every line's ``t``, so a second into the file is
a second into the session and there is nothing to guess.

One mono WAV per lane (``mic.wav``, ``far.wav``), 16 kHz, 16-bit: the names and
format ``recordings/<call>/`` already uses, so the tools in ``bench/`` read a
recorded session as they read a recorded call. About 115 MB per lane per hour
(16 000 samples/s x 2 bytes; arithmetic, not a measurement).

Writing happens on a thread of its own. The event loop only queues frames: a
disk that stalls must not stall the audio path with it.

Reading is ``stereo_range``: a two-channel WAV (left the mic, right the far
side) composed on request from the two mono files, any byte range of it, so a
browser can play and seek a session through one ``<audio>`` element without
anything new being written to disk.
"""

from __future__ import annotations

import logging
import os
import queue
import shutil
import struct
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from core.protocol import SAMPLE_RATE

log = logging.getLogger("susurro.audio")

LANES = ("mic", "far")
BYTES_PER_SAMPLE = 2
HEADER_BYTES = 44

#: A frame that lands further than this past the end of what its lane has
#: written is preceded by silence to keep it on the clock. Smaller differences
#: are arrival jitter, and padding those would put a click in every other frame.
#: So the file may trail the session clock by up to this much. Chosen, not
#: measured: a tenth of a second is below what lining a line up by ear notices.
GAP_TOLERANCE_US = 100_000

#: Headers are rewritten this often (seconds of audio per lane), so a core that
#: dies mid-call leaves files whose headers are at most this far behind.
HEADER_EVERY_S = 5.0

#: How often the free space on the disk is looked at while writing.
DISK_CHECK_EVERY_S = 60.0


def wav_header(data_bytes: int, *, channels: int = 1, rate: int = SAMPLE_RATE) -> bytes:
    """A canonical 44-byte PCM WAV header for 16-bit samples."""
    block = channels * BYTES_PER_SAMPLE
    return struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF", 36 + data_bytes, b"WAVE",
        b"fmt ", 16, 1, channels, rate, rate * block, block, 8 * BYTES_PER_SAMPLE,
        b"data", data_bytes,
    )


@dataclass(frozen=True, slots=True)
class AudioSpan:
    """What a recorder wrote: where on the session clock, and how much."""

    t0: float
    t1: float
    bytes: int

    def to_dict(self) -> dict[str, object]:
        return {
            "lanes": list(LANES),
            "rate": SAMPLE_RATE,
            "t0": round(self.t0, 3),
            "t1": round(self.t1, 3),
            "bytes": self.bytes,
        }


class _LaneFile:
    """One lane's WAV, written forward only."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.handle = open(path, "w+b")  # noqa: SIM115 - closed by close()
        self.handle.write(wav_header(0))
        self.samples = 0
        self._header_at = 0

    def write(self, position: int, pcm: bytes) -> None:
        """Write ``pcm`` at sample ``position``, or right after what is there."""
        count = len(pcm) // BYTES_PER_SAMPLE
        if position < self.samples:
            # Earlier than what is already there. The session clock never runs
            # backwards per lane, so this is the tolerated jitter catching up.
            # Write on from the end rather than over what was written.
            position = self.samples
        gap = position - self.samples
        if gap * 1_000_000 // SAMPLE_RATE > GAP_TOLERANCE_US:
            self._silence(gap)
        self.handle.write(pcm[: count * BYTES_PER_SAMPLE])
        self.samples += count
        if self.samples - self._header_at >= HEADER_EVERY_S * SAMPLE_RATE:
            self.fix_header()

    def _silence(self, samples: int) -> None:
        chunk = b"\x00" * (BYTES_PER_SAMPLE * SAMPLE_RATE)
        left = samples * BYTES_PER_SAMPLE
        while left > 0:
            piece = min(left, len(chunk))
            self.handle.write(chunk[:piece])
            left -= piece
        self.samples += samples

    def fix_header(self) -> None:
        end = self.handle.tell()
        self.handle.seek(0)
        self.handle.write(wav_header(self.samples * BYTES_PER_SAMPLE))
        self.handle.seek(end)
        self.handle.flush()
        self._header_at = self.samples

    def close(self) -> None:
        self.fix_header()
        os.fsync(self.handle.fileno())
        self.handle.close()


_STOP = object()


class AudioRecorder:
    """Both lanes of one session, as WAV files on the session clock.

    ``t0_us`` is where on the session clock the recording starts: 0 when it
    starts with the session, later when audio is turned on mid-call. Sample
    ``n`` of a file is session time ``t0 + n / 16000``.

    ``on_problem`` is called, from the writer thread, with a sentence when
    writing stops by itself (the disk filled up, or a write failed). The
    caller decides what to tell people; nothing more is written after it.
    """

    def __init__(
        self,
        directory: Path | str,
        t0_us: int = 0,
        *,
        min_free_bytes: int = 0,
        on_problem: Callable[[str], None] | None = None,
        disk_usage: Callable[[Path], int] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.directory = Path(directory)
        self.t0_us = t0_us
        self.min_free_bytes = min_free_bytes
        self.on_problem = on_problem
        self._free = disk_usage or (lambda path: shutil.disk_usage(path).free)
        self._clock = clock
        self._queue: queue.SimpleQueue[object] = queue.SimpleQueue()
        self._files: dict[str, _LaneFile] = {}
        self._stopped: str | None = None
        self._checked_at: float | None = None
        self.directory.mkdir(parents=True, exist_ok=True)
        self._check_disk()
        self._thread = threading.Thread(
            target=self._run, name="susurro-audio-recorder", daemon=True
        )
        self._thread.start()

    @property
    def problem(self) -> str | None:
        """Why writing stopped by itself, or ``None`` while it has not."""
        return self._stopped

    def write(self, lane: str, timestamp_us: int, pcm: bytes) -> None:
        """Queue one frame. Never blocks, never raises: the audio path is hot."""
        if lane in LANES and self._stopped is None:
            self._queue.put((lane, timestamp_us, pcm))

    def close(self) -> AudioSpan:
        """Write what is queued, finish the headers, and say what was written.

        Blocks until the writer is done: call it from a thread.
        """
        self._queue.put(_STOP)
        self._thread.join()
        samples = max((lane.samples for lane in self._files.values()), default=0)
        size = sum(
            HEADER_BYTES + lane.samples * BYTES_PER_SAMPLE for lane in self._files.values()
        )
        t0 = self.t0_us / 1_000_000
        return AudioSpan(t0=t0, t1=t0 + samples / SAMPLE_RATE, bytes=size)

    # -- the writer thread ----------------------------------------------------- #

    def _run(self) -> None:
        while (item := self._queue.get()) is not _STOP:
            if self._stopped is not None:
                continue
            lane, timestamp_us, pcm = item  # type: ignore[misc]
            try:
                self._write(lane, timestamp_us, pcm)
            except OSError as exc:
                self._stop(f"could not write the session audio: {exc}")
        for lane in self._files.values():
            try:
                lane.close()
            except OSError:
                log.warning("could not finish %s", lane.path, exc_info=True)

    def _write(self, lane: str, timestamp_us: int, pcm: bytes) -> None:
        if not self._check_disk():
            return
        target = self._files.get(lane)
        if target is None:
            target = self._files[lane] = _LaneFile(self.directory / f"{lane}.wav")
        position = max(0, (timestamp_us - self.t0_us) * SAMPLE_RATE // 1_000_000)
        target.write(position, pcm)

    def _check_disk(self) -> bool:
        if self._stopped is not None:
            return False
        moment = self._clock()
        if self._checked_at is not None and moment - self._checked_at < DISK_CHECK_EVERY_S:
            return True
        self._checked_at = moment
        if not self.min_free_bytes:
            return True
        try:
            free = self._free(self.directory)
        except OSError:
            return True
        if free < self.min_free_bytes:
            self._stop(
                f"stopped recording audio: {free // 1_000_000} MB free on the disk, "
                f"below the {self.min_free_bytes // 1_000_000} MB kept free "
                "([session] audio_min_free_mb). What was recorded is kept."
            )
            return False
        return True

    def _stop(self, reason: str) -> None:
        self._stopped = reason
        log.warning("%s", reason)
        if self.on_problem is not None:
            try:
                self.on_problem(reason)
            except Exception:  # noqa: BLE001 - the writer must still finish
                log.exception("audio problem callback failed")


# -- reading ------------------------------------------------------------------ #


def lane_samples(path: Path) -> int:
    """Samples in a lane file, from its size: a header left stale by a crash
    must not hide the audio after it."""
    try:
        size = path.stat().st_size
    except FileNotFoundError:
        return 0
    return max(0, size - HEADER_BYTES) // BYTES_PER_SAMPLE


def stereo_size(directory: Path) -> int:
    """Bytes in the composed two-channel file, header included."""
    frames = max(lane_samples(directory / f"{lane}.wav") for lane in LANES)
    return HEADER_BYTES + frames * 2 * BYTES_PER_SAMPLE


def stereo_range(directory: Path, start: int, end: int) -> bytes:
    """Bytes ``start`` to ``end`` (inclusive) of the composed stereo WAV.

    Left channel the mic lane, right channel the far lane; a lane that is
    shorter, or was never recorded, is silence. Byte ``k`` of the data is
    sample ``k // 4`` of channel ``(k % 4) // 2``.
    """
    total = stereo_size(directory)
    if start < 0 or end < start or start >= total:
        raise ValueError(f"range {start}-{end} is outside 0-{total - 1}")
    end = min(end, total - 1)
    header = wav_header(total - HEADER_BYTES, channels=2)
    out = bytearray()
    if start < HEADER_BYTES:
        out += header[start : min(end + 1, HEADER_BYTES)]
    if end >= HEADER_BYTES:
        first = max(start, HEADER_BYTES) - HEADER_BYTES
        last = end - HEADER_BYTES
        frame_first, frame_last = first // 4, last // 4
        frames = frame_last - frame_first + 1
        block = bytearray(frames * 4)
        for channel, lane in enumerate(LANES):
            mono = _read_samples(directory / f"{lane}.wav", frame_first, frames)
            offset = channel * BYTES_PER_SAMPLE
            block[offset::4] = mono[0::2]
            block[offset + 1 :: 4] = mono[1::2]
        out += block[first - frame_first * 4 : last - frame_first * 4 + 1]
    return bytes(out)


def _read_samples(path: Path, first: int, count: int) -> bytes:
    """``count`` samples from ``first``, padded with silence past the end."""
    want = count * BYTES_PER_SAMPLE
    try:
        with open(path, "rb") as handle:
            handle.seek(HEADER_BYTES + first * BYTES_PER_SAMPLE)
            data = handle.read(want)
    except FileNotFoundError:
        data = b""
    data = data[: len(data) - len(data) % BYTES_PER_SAMPLE]
    return data + b"\x00" * (want - len(data))
