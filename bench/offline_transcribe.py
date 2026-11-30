"""Re-transcribe a recorded two-lane call offline, segment by segment.

Whole-file decoding loops and drops stretches (see the turbo evaluation), so
each lane is cut with the core's own silero VAD first and every utterance is
sent to a whisper.cpp server on its own, with the profile's vocabulary as the
prompt. Runs as fast as the server answers, not at real-time pace.

    python -m bench.offline_transcribe recordings/<call> --stt-url http://127.0.0.1:8082 \
        --profile es-lamula-process --language es
"""

from __future__ import annotations

import argparse
import io
import json
import sys
import time
import wave
from pathlib import Path

import httpx
import numpy as np

from core.session.profiles import ProfileStore
from core.session.vocabulary import as_prompt, extract
from core.vad import SileroDetector, VadEvent

SAMPLE_RATE = 16000
WINDOW = 512
PAD_S = 0.25
MAX_SEGMENT_S = 28.0


def read_lane(path: Path) -> np.ndarray:
    with wave.open(str(path)) as wav:
        if wav.getframerate() != SAMPLE_RATE or wav.getnchannels() != 1:
            sys.exit(f"{path}: expected 16 kHz mono")
        return np.frombuffer(wav.readframes(wav.getnframes()), dtype=np.int16)


def segments(pcm: np.ndarray, end_windows: int) -> list[tuple[float, float]]:
    """Utterance spans in seconds, split when longer than MAX_SEGMENT_S."""
    detector = SileroDetector(end_windows=end_windows)
    spans: list[tuple[float, float]] = []
    start = None
    for i in range(0, len(pcm) - WINDOW + 1, WINDOW):
        for event in detector.push(pcm[i : i + WINDOW].tobytes()):
            t = i / SAMPLE_RATE
            if event is VadEvent.SPEECH_START:
                start = t
            elif event is VadEvent.SPEECH_END and start is not None:
                spans.append((start, t))
                start = None
    if start is not None:
        spans.append((start, len(pcm) / SAMPLE_RATE))
    out = []
    for a, b in spans:
        while b - a > MAX_SEGMENT_S:
            out.append((a, a + MAX_SEGMENT_S))
            a += MAX_SEGMENT_S
        out.append((a, b))
    return out


def wav_bytes(pcm: np.ndarray) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(SAMPLE_RATE)
        wav.writeframes(pcm.tobytes())
    return buf.getvalue()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("call", type=Path, help="directory holding mic.wav and far.wav")
    ap.add_argument("--stt-url", default="http://127.0.0.1:8082")
    ap.add_argument("--language", default="es")
    ap.add_argument("--profile", help="profile id whose vocabulary becomes the prompt")
    ap.add_argument("--profiles-dir", default="profiles")
    ap.add_argument("--end-windows", type=int, default=24)
    ap.add_argument("--out", type=Path, help="default: <call>/transcript_offline.jsonl")
    args = ap.parse_args()

    prompt = ""
    if args.profile:
        profile = ProfileStore(args.profiles_dir).load(args.profile)
        prompt = as_prompt(extract(profile.context))
    out_path = args.out or args.call / "transcript_offline.jsonl"
    client = httpx.Client(base_url=args.stt_url, timeout=120)

    lines = []
    for lane in ("mic", "far"):
        pcm = read_lane(args.call / f"{lane}.wav")
        spans = segments(pcm, args.end_windows)
        print(f"{lane}: {len(spans)} segments", file=sys.stderr, flush=True)
        started = time.monotonic()
        for n, (a, b) in enumerate(spans, 1):
            lo = max(0, int((a - PAD_S) * SAMPLE_RATE))
            hi = min(len(pcm), int((b + PAD_S) * SAMPLE_RATE))
            data = {"response_format": "json", "language": args.language, "temperature": "0.0"}
            if prompt:
                data["prompt"] = prompt
            response = client.post(
                "/inference",
                files={"file": ("seg.wav", wav_bytes(pcm[lo:hi]), "audio/wav")},
                data=data,
            )
            response.raise_for_status()
            text = response.json().get("text", "").strip()
            if text and not (text.startswith("[") and text.endswith("]")):
                lines.append({"lane": lane, "t": round(a, 2), "end": round(b, 2), "text": text})
            if n % 25 == 0:
                print(f"  {lane} {n}/{len(spans)} ({time.monotonic() - started:.0f}s)",
                      file=sys.stderr, flush=True)

    lines.sort(key=lambda line: line["t"])
    with out_path.open("w", encoding="utf-8") as fh:
        for line in lines:
            fh.write(json.dumps(line, ensure_ascii=False) + "\n")
    print(f"wrote {len(lines)} lines to {out_path}", file=sys.stderr)


if __name__ == "__main__":
    main()
