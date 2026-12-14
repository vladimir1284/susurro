"""Session audio: written on the session clock, read back as one stereo file.

The point of the recorder is that a second into the file is a second into the
session. The first real meeting reviewed afterwards had its audio recorded on
the side, and lining it up took a guessed offset of 171 seconds.
"""

from __future__ import annotations

import struct
import threading
import wave
from pathlib import Path

import pytest

from core.session.audio import (
    GAP_TOLERANCE_US,
    HEADER_BYTES,
    AudioRecorder,
    stereo_range,
    stereo_size,
)

RATE = 16_000
FRAME_US = 20_000
FRAME_SAMPLES = 320


def tone(value: int, samples: int = FRAME_SAMPLES) -> bytes:
    return struct.pack(f"<{samples}h", *([value] * samples))


def samples_of(path: Path) -> list[int]:
    with wave.open(str(path), "rb") as wav:
        assert wav.getframerate() == RATE
        assert wav.getnchannels() == 1
        assert wav.getsampwidth() == 2
        raw = wav.readframes(wav.getnframes())
    return list(struct.unpack(f"<{len(raw) // 2}h", raw))


def record(tmp_path: Path, frames: list[tuple[str, int, bytes]], **kwargs) -> AudioRecorder:
    recorder = AudioRecorder(tmp_path, **kwargs)
    for lane, timestamp_us, pcm in frames:
        recorder.write(lane, timestamp_us, pcm)
    return recorder


class TestTheSessionClock:
    def test_a_frame_lands_at_its_timestamp(self, tmp_path: Path) -> None:
        # Three seconds in: sample 48 000. The whole feature rests on this.
        recorder = record(tmp_path, [("far", 3_000_000, tone(7))])
        span = recorder.close()
        far = samples_of(tmp_path / "far.wav")
        assert far[: 3 * RATE] == [0] * (3 * RATE)
        assert far[3 * RATE : 3 * RATE + FRAME_SAMPLES] == [7] * FRAME_SAMPLES
        assert span.t0 == 0.0
        assert span.t1 == pytest.approx(3.02)

    def test_contiguous_frames_are_written_back_to_back(self, tmp_path: Path) -> None:
        frames = [("mic", i * FRAME_US, tone(i + 1)) for i in range(50)]
        record(tmp_path, frames).close()
        mic = samples_of(tmp_path / "mic.wav")
        assert len(mic) == 50 * FRAME_SAMPLES
        assert mic[::FRAME_SAMPLES] == list(range(1, 51))

    def test_jitter_is_not_padded(self, tmp_path: Path) -> None:
        # A frame arriving a few milliseconds late is not a gap: padding it
        # would put a click into the audio every time the network hiccups.
        frames = [("mic", 0, tone(1)), ("mic", FRAME_US + 7_000, tone(2))]
        record(tmp_path, frames).close()
        assert samples_of(tmp_path / "mic.wav") == [1] * FRAME_SAMPLES + [2] * FRAME_SAMPLES

    def test_a_gap_is_kept_as_silence(self, tmp_path: Path) -> None:
        # A capture client that reconnects after two seconds: what it says next
        # must still be two seconds later in the file.
        gap_us = 2_000_000
        frames = [("far", 0, tone(1)), ("far", FRAME_US + gap_us, tone(2))]
        record(tmp_path, frames).close()
        far = samples_of(tmp_path / "far.wav")
        resume = (FRAME_US + gap_us) * RATE // 1_000_000
        assert far[resume] == 2
        assert set(far[FRAME_SAMPLES:resume]) == {0}

    def test_the_file_never_trails_by_more_than_the_tolerance(self, tmp_path: Path) -> None:
        # Each frame 5 ms later than back-to-back: the drift builds up, and is
        # paid back with silence once it passes the tolerance.
        frames = [("mic", i * (FRAME_US + 5_000), tone(1)) for i in range(100)]
        record(tmp_path, frames).close()
        written = len(samples_of(tmp_path / "mic.wav"))
        expected_end = (99 * (FRAME_US + 5_000)) * RATE // 1_000_000 + FRAME_SAMPLES
        trail_us = (expected_end - written) * 1_000_000 // RATE
        assert 0 <= trail_us <= GAP_TOLERANCE_US

    def test_audio_turned_on_mid_call_starts_at_its_own_t0(self, tmp_path: Path) -> None:
        recorder = record(tmp_path, [("mic", 10_000_000, tone(3))], t0_us=10_000_000)
        span = recorder.close()
        assert samples_of(tmp_path / "mic.wav")[0] == 3
        assert span.t0 == 10.0

    def test_unknown_lanes_are_ignored(self, tmp_path: Path) -> None:
        record(tmp_path, [("side", 0, tone(1))]).close()
        assert not (tmp_path / "side.wav").exists()


class TestFiles:
    def test_the_header_is_right_after_closing(self, tmp_path: Path) -> None:
        span = record(tmp_path, [("mic", 0, tone(1)), ("far", 0, tone(2))]).close()
        for lane in ("mic", "far"):
            assert len(samples_of(tmp_path / f"{lane}.wav")) == FRAME_SAMPLES
        assert span.bytes == 2 * (HEADER_BYTES + FRAME_SAMPLES * 2)

    def test_writing_happens_off_the_calling_thread(self, tmp_path: Path, monkeypatch) -> None:
        threads: set[str] = set()
        from core.session import audio

        original = audio._LaneFile.write

        def spy(self, position, pcm):
            threads.add(threading.current_thread().name)
            return original(self, position, pcm)

        monkeypatch.setattr(audio._LaneFile, "write", spy)
        record(tmp_path, [("mic", 0, tone(1))]).close()
        assert threads == {"susurro-audio-recorder"}

    def test_a_full_disk_stops_the_audio_and_says_so(self, tmp_path: Path) -> None:
        problems: list[str] = []
        recorder = record(
            tmp_path,
            [("mic", 0, tone(1))],
            min_free_bytes=1_000_000_000,
            disk_usage=lambda path: 10_000_000,
            on_problem=problems.append,
        )
        recorder.close()
        assert recorder.problem is not None
        assert problems and "MB free" in problems[0]
        assert not (tmp_path / "mic.wav").exists()

    def test_enough_disk_records(self, tmp_path: Path) -> None:
        recorder = record(
            tmp_path,
            [("mic", 0, tone(1))],
            min_free_bytes=1_000,
            disk_usage=lambda path: 10_000_000,
        )
        recorder.close()
        assert recorder.problem is None
        assert samples_of(tmp_path / "mic.wav") == [1] * FRAME_SAMPLES


class TestStereo:
    def test_left_is_the_mic_and_right_the_far_side(self, tmp_path: Path) -> None:
        record(tmp_path, [("mic", 0, tone(1)), ("far", 0, tone(2))]).close()
        total = stereo_size(tmp_path)
        whole = stereo_range(tmp_path, 0, total - 1)
        path = tmp_path / "both.wav"
        path.write_bytes(whole)
        with wave.open(str(path), "rb") as wav:
            assert wav.getnchannels() == 2
            assert wav.getnframes() == FRAME_SAMPLES
            raw = wav.readframes(2)
        assert struct.unpack("<4h", raw) == (1, 2, 1, 2)

    def test_a_missing_lane_is_silence(self, tmp_path: Path) -> None:
        record(tmp_path, [("mic", 0, tone(5))]).close()
        data = stereo_range(tmp_path, HEADER_BYTES, HEADER_BYTES + 7)
        assert struct.unpack("<4h", data) == (5, 0, 5, 0)

    def test_any_range_matches_the_whole(self, tmp_path: Path) -> None:
        frames = [("mic", i * FRAME_US, tone(i)) for i in range(10)]
        frames += [("far", i * FRAME_US, tone(-i)) for i in range(7)]
        record(tmp_path, frames).close()
        total = stereo_size(tmp_path)
        whole = stereo_range(tmp_path, 0, total - 1)
        for start, end in [(0, 10), (43, 44), (45, 1001), (1003, total - 1), (17, 17)]:
            assert stereo_range(tmp_path, start, end) == whole[start : end + 1]

    def test_a_header_left_stale_by_a_crash_does_not_hide_audio(self, tmp_path: Path) -> None:
        (tmp_path / "mic.wav").write_bytes(b"\x00" * HEADER_BYTES + tone(9))
        assert stereo_size(tmp_path) == HEADER_BYTES + FRAME_SAMPLES * 4

    def test_a_range_past_the_end_is_refused(self, tmp_path: Path) -> None:
        record(tmp_path, [("mic", 0, tone(1))]).close()
        with pytest.raises(ValueError):
            stereo_range(tmp_path, stereo_size(tmp_path), stereo_size(tmp_path) + 10)
