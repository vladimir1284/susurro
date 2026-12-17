"""Put the user's notes into the offline transcript of the same call.

A recorded session keeps the notes typed in the console (``user_notes``) on the
session clock: seconds since Start. An offline re-transcription
(``bench.offline_transcribe``) is on the audio file's clock, which started
whenever the recorder did. The offset between the two is found by matching the
live transcript's lines against the offline ones, so nobody has to note when
they pressed Start.

A session recorded with its audio by the core (``[session] record_audio``, or
*audio* chosen in the console) needs no matching: its audio is on the session
clock already, starting at ``audio.t0``, and that is the offset used.

Notes from a plain text file can be added too (``--notes-file``): one per line,
optionally starting with ``m:ss`` or ``h:mm:ss`` on the session clock, bare or
as the console exports them (``- [m:ss] text``).

The output is one Markdown timeline, notes marked where they were typed, then
the notes again as a list: the input to the review that turns a call into a
list of things to do.

    python -m bench.merge_notes sessions/<id>.json recordings/<call>/transcript_offline.jsonl
"""

from __future__ import annotations

import argparse
import difflib
import json
import re
import statistics
import sys
from pathlib import Path

from core.session.history import HistoryStore, UserNote, clock

#: Lines shorter than this many words match too easily to place anything.
MIN_WORDS = 5
#: How alike two lines must be to count as the same utterance.
MIN_RATIO = 0.75

_STAMP = re.compile(r"^\s*(?:-\s*)?\[?(?:(\d+):)?(\d{1,2}):(\d{2})\]?\s+(.*)$")


def normalize(text: str) -> str:
    return re.sub(r"[^\w ]+", "", text.lower()).strip()


def estimate_offset(live: list[dict], offline: list[dict]) -> tuple[float, int]:
    """Seconds to add to a session time to get the audio file's time.

    The median over every live line that has a close match on the same lane,
    and how many matched. Lines are short and the two passes cut them
    differently, so single matches are noisy; the median is not.
    """
    deltas = []
    by_lane: dict[str, list[dict]] = {}
    for line in offline:
        by_lane.setdefault(line["lane"], []).append(line)
    for line in live:
        text = normalize(line["text"])
        if len(text.split()) < MIN_WORDS:
            continue
        best, best_ratio = None, MIN_RATIO
        for candidate in by_lane.get(line["lane"], []):
            ratio = difflib.SequenceMatcher(None, text, normalize(candidate["text"])).ratio()
            if ratio > best_ratio:
                best, best_ratio = candidate, ratio
        if best is not None:
            deltas.append(best["t"] - line["t"])
    if not deltas:
        raise SystemExit("no live line matches the offline transcript: pass --offset")
    return statistics.median(deltas), len(deltas)


def recorded_offset(recording) -> float | None:
    """The offset for audio the core recorded itself, ``None`` for any other.

    The core writes a session's audio on the session clock, from ``t0``: audio
    time = session time - t0.
    """
    if not recording.audio:
        return None
    return -float(recording.audio.get("t0", 0.0))


def notes_from_file(path: Path) -> list[UserNote]:
    """Notes typed outside the console. Unstamped ones get t = -1: listed, not placed."""
    notes = []
    for n, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not raw.strip() or raw.lstrip().startswith("#"):
            # Blank, or a Markdown heading such as the console export's title.
            continue
        match = _STAMP.match(raw)
        if match:
            hours, minutes, seconds, text = match.groups()
            t = int(hours or 0) * 3600 + int(minutes) * 60 + int(seconds)
            notes.append(UserNote(note_id=f"f-{n}", text=text.strip(), t=float(t)))
        else:
            notes.append(UserNote(note_id=f"f-{n}", text=raw.strip(), t=-1.0))
    return notes


def render(offline: list[dict], notes: list[UserNote], offset: float) -> str:
    """Notes are given on the session clock and shown on it, next to the line
    the audio file had reached when they were typed."""
    events: list[tuple[float, int, object]] = [(line["t"], 1, line) for line in offline]
    placed = [note for note in notes if note.t >= 0]
    events += [(note.t + offset, 0, note) for note in placed]
    out = ["## Timeline", ""]
    for audio_t, _, event in sorted(events, key=lambda item: item[:2]):
        if isinstance(event, UserNote):
            out += [f"> **Note [{clock(event.t)}]:** {event.text}", ""]
        else:
            who = "Them" if event["lane"] == "far" else "You"
            session_t = clock(audio_t - offset) if audio_t >= offset else "-" + clock(offset - audio_t)
            out += [f"[{session_t}] **{who}:** {event['text']}", ""]
    out += ["## Your notes", ""]
    for note in notes:
        when = clock(note.t) if note.t >= 0 else "no time"
        out.append(f"- [{when}] {note.text}")
    return "\n".join(out).rstrip() + "\n"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("session", type=Path, help="the recorded session's JSON file")
    ap.add_argument("offline", type=Path, help="transcript_offline.jsonl of the same call")
    ap.add_argument("--notes-file", type=Path, help="extra notes, one per line")
    ap.add_argument("--offset", type=float, help="audio time minus session time, in seconds")
    ap.add_argument(
        "--match", action="store_true",
        help="find the offset by matching lines even if the core recorded the audio "
        "(for an offline transcript of audio recorded some other way)",
    )
    ap.add_argument("--out", type=Path, help="default: next to the offline transcript")
    args = ap.parse_args()

    recording = HistoryStore(args.session.parent, enabled=True).load(args.session.stem)
    offline = [json.loads(line) for line in args.offline.read_text(encoding="utf-8").splitlines()]
    notes = list(recording.user_notes)
    if args.notes_file:
        notes += notes_from_file(args.notes_file)
    notes.sort(key=lambda note: (note.t < 0, note.t))

    recorded = None if args.match else recorded_offset(recording)
    if args.offset is not None:
        offset = args.offset
    elif recorded is not None:
        offset = recorded
        print(f"offset {offset:+.1f} s: the session's own audio", file=sys.stderr)
    else:
        live = [{"lane": line.lane, "text": line.text, "t": line.t} for line in recording.lines]
        offset, matched = estimate_offset(live, offline)
        print(f"offset {offset:+.1f} s from {matched} matched lines", file=sys.stderr)

    out_path = args.out or args.offline.with_name("review.md")
    out_path.write_text(
        f"# Call review: session {recording.session_id}\n\n"
        f"- Audio time = session time {offset:+.1f} s\n"
        f"- Notes: {len(notes)}\n\n" + render(offline, notes, offset),
        encoding="utf-8",
    )
    print(f"wrote {out_path}", file=sys.stderr)


if __name__ == "__main__":
    main()
