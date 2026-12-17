"""Session recording and export.

**Off by default.** The point of this project is that a conversation stays on
machines you own; writing every meeting to disk unasked would undercut that. A
recording has to be switched on, in configuration or for one session from the
console, it lands in one directory that is easy to find and delete, and the
console says when it is happening.

A recorded session is one JSON file: the profile it used, when it ran, the
committed transcript, the hints with the metrics they came with, the questions
typed into the console with their answers, the notes the user typed during
the call, and the notes the assistant summarized the conversation into. The notes are kept so that an answer can be
checked afterwards against what the model was actually given. JSON
because it is the lossless form; Markdown is rendered from it on demand, since
a format you can regenerate is not worth storing twice.

A session recorded with its audio also has ``<session_id>.audio/`` beside its
JSON file, holding ``mic.wav`` and ``far.wav`` on the session clock (see
``core.session.audio``); the JSON says where on that clock the audio starts and
ends.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import tempfile
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

#: 2 added ``questions`` and ``notes``; 3 added ``user_notes``; 4 added
#: ``audio``. Older files still load, without what they lack.
SCHEMA_VERSION = 4


class HistoryError(Exception):
    code = "history_failed"


@dataclass(frozen=True, slots=True)
class Line:
    lane: str
    text: str
    t: float
    dur: float
    seq: int


@dataclass(frozen=True, slots=True)
class Hint:
    hint_id: str
    trigger: str
    mode: str
    text: str
    reason: str
    #: Transcript time the hint was written at, so an export can put it after
    #: the question it answered rather than in a list at the end.
    at: float = 0.0
    tokens: int | None = None
    ttft_ms: int | None = None


@dataclass(frozen=True, slots=True)
class Question:
    ask_id: str
    question: str
    answer: str
    reason: str
    #: Transcript time the question was asked at.
    at: float = 0.0
    tokens: int | None = None
    ttft_ms: int | None = None


@dataclass(frozen=True, slots=True)
class UserNote:
    """Something the user typed during the call to remember.

    ``t`` is on the transcript's clock (seconds since the session started), so
    a note sorts among the lines it was written next to, and a later pass over
    the audio can find what was being said when it was typed.
    """

    note_id: str
    text: str
    t: float


@dataclass(frozen=True, slots=True)
class ContextNote:
    """A summary the assistant wrote, and the transcript lines it covers."""

    text: str
    first: int
    end: int
    level: int = 1


@dataclass
class Recording:
    """One session, accumulating in memory until it is stopped."""

    session_id: str
    profile_id: str
    language: str
    mode: str
    started_at: str
    lines: list[Line] = field(default_factory=list)
    hints: list[Hint] = field(default_factory=list)
    questions: list[Question] = field(default_factory=list)
    #: The notes as they stood when the recording was last written. Replaced
    #: rather than appended to, because a merge replaces notes too.
    notes: list[ContextNote] = field(default_factory=list)
    user_notes: list[UserNote] = field(default_factory=list)
    ended_at: str | None = None
    #: Where on the session clock the recorded audio starts and ends, and its
    #: size: ``AudioSpan.to_dict()``. ``None`` when no audio was recorded.
    audio: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": SCHEMA_VERSION,
            "session_id": self.session_id,
            "profile_id": self.profile_id,
            "language": self.language,
            "mode": self.mode,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "lines": [asdict(line) for line in self.lines],
            "hints": [asdict(hint) for hint in self.hints],
            "questions": [asdict(question) for question in self.questions],
            "notes": [asdict(note) for note in self.notes],
            "user_notes": [asdict(note) for note in self.user_notes],
            "audio": self.audio,
        }

    @classmethod
    def from_dict(cls, raw: Any, *, source: str = "<dict>") -> Recording:
        if not isinstance(raw, dict):
            raise HistoryError(f"{source}: expected a JSON object")
        try:
            return cls(
                session_id=raw["session_id"],
                profile_id=raw["profile_id"],
                language=raw["language"],
                mode=raw["mode"],
                started_at=raw["started_at"],
                ended_at=raw.get("ended_at"),
                lines=[Line(**line) for line in raw.get("lines", [])],
                hints=[Hint(**hint) for hint in raw.get("hints", [])],
                questions=[Question(**q) for q in raw.get("questions", [])],
                notes=[ContextNote(**note) for note in raw.get("notes", [])],
                user_notes=[UserNote(**note) for note in raw.get("user_notes", [])],
                audio=raw.get("audio"),
            )
        except (KeyError, TypeError) as exc:
            raise HistoryError(f"{source}: not a readable recording: {exc}") from exc


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def clock(seconds: float) -> str:
    """``m:ss`` since the session started, or ``h:mm:ss`` past an hour."""
    whole = max(0, int(seconds))
    hours, rest = divmod(whole, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def render_markdown(recording: Recording) -> str:
    """A transcript a person can read, or paste into notes.

    Hints are interleaved with the conversation rather than listed at the end:
    read afterwards, what matters is which question a suggestion answered.
    """
    out = [
        f"# Session {recording.session_id}",
        "",
        f"- Profile: `{recording.profile_id}` ({recording.language}, {recording.mode})",
        f"- Started: {recording.started_at}",
        f"- Ended: {recording.ended_at or 'not recorded'}",
        "",
        "## Transcript",
        "",
    ]
    if not (
        recording.lines or recording.hints or recording.questions or recording.user_notes
    ):
        out.append("_Nothing was said._")
        return "\n".join(out) + "\n"

    # Sorted by transcript time, with hints after the line they follow: the
    # second element of the key is 0 for speech and 1 for a hint, so a hint
    # written at the same moment lands below the sentence it answers.
    events: list[tuple[float, int, int, object]] = [
        (line.t, 0, index, line) for index, line in enumerate(recording.lines)
    ]
    events += [
        (hint.at, 1, index, hint) for index, hint in enumerate(recording.hints)
    ]
    events += [
        (question.at, 2, index, question)
        for index, question in enumerate(recording.questions)
    ]
    # A note sorts before a line stamped at the same moment: it was typed
    # about what came before, not about the sentence that follows.
    events += [
        (note.t, -1, index, note) for index, note in enumerate(recording.user_notes)
    ]

    for *_, event in sorted(events, key=lambda item: item[:3]):
        if isinstance(event, UserNote):
            out.append(f"> **Note [{clock(event.t)}]:** {event.text}")
            out.append("")
        elif isinstance(event, Line):
            who = "**Them:**" if event.lane == "far" else "**You:**"
            out.append(f"{who} {event.text}")
            out.append("")
        elif isinstance(event, Question):
            out.append(f"> **Question:** {event.question}")
            out.append(">")
            label = "Answer" if event.reason == "complete" else f"Answer ({event.reason})"
            answer = event.answer.strip().splitlines() or ["_(none)_"]
            out.append(f"> _{label}:_")
            for chunk in answer:
                out.append(f"> {chunk}")
            out.append("")
        else:
            detail = f"{event.trigger}, {event.mode}"
            if event.ttft_ms is not None:
                detail += f", {event.ttft_ms} ms to first token"
            out.append(f"> _Hint ({detail}):_")
            for chunk in event.text.strip().splitlines():
                out.append(f"> {chunk}")
            out.append("")
    if recording.user_notes:
        # Again, on their own: what a review after the call starts from.
        out += ["## Your notes", ""]
        for note in recording.user_notes:
            out.append(f"- [{clock(note.t)}] {note.text}")
        out.append("")
    if recording.notes:
        # What the assistant was working from when it answered. At the end
        # rather than interleaved: a note is written minutes after the lines
        # it covers, and it is read to audit an answer, not the conversation.
        out += ["## Assistant notes", ""]
        for note in recording.notes:
            out.append(f"_Lines {note.first + 1} to {note.end}:_")
            out.append("")
            out.append(note.text.strip())
            out.append("")
    return "\n".join(out).rstrip() + "\n"


class HistoryStore:
    """Recorded sessions on disk, newest first.

    ``enabled`` and ``audio`` are what a session records unless the console
    says otherwise: the transcript, and its audio too. ``from_console`` lets
    the console choose per session; with it off, the configuration decides
    alone and nothing can be recorded unless ``enabled`` is set.
    """

    def __init__(
        self,
        directory: Path | str,
        enabled: bool = False,
        *,
        audio: bool = False,
        from_console: bool = False,
    ) -> None:
        self.directory = Path(directory)
        self.enabled = enabled
        self.audio = audio
        self.from_console = from_console

    @property
    def writable(self) -> bool:
        """Whether any session may be recorded here at all."""
        return self.enabled or self.from_console

    @property
    def default_level(self) -> str:
        """``off``, ``transcript`` or ``audio``: a session's level unless chosen."""
        if not self.enabled:
            return "off"
        return "audio" if self.audio else "transcript"

    def audio_dir(self, session_id: str) -> Path:
        self._check_id(session_id)
        return self.directory / f"{session_id}.audio"

    def save(self, recording: Recording) -> Path:
        if not self.writable:
            raise HistoryError("recording is disabled")
        self._check_id(recording.session_id)
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self.directory / f"{recording.session_id}.json"
        # Same atomic write as profiles: a crash must not leave half a
        # transcript where a whole one used to be.
        handle = tempfile.NamedTemporaryFile(  # noqa: SIM115
            "w", encoding="utf-8", dir=self.directory,
            prefix=f".{recording.session_id}.", suffix=".tmp", delete=False,
        )
        try:
            with handle:
                json.dump(recording.to_dict(), handle, indent=2, ensure_ascii=False)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(handle.name, path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(handle.name)
            raise
        return path

    def load(self, session_id: str) -> Recording:
        self._check_id(session_id)
        path = self.directory / f"{session_id}.json"
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise HistoryError(f"no session {session_id!r}") from exc
        except json.JSONDecodeError as exc:
            raise HistoryError(f"{path}: invalid JSON: {exc.msg}") from exc
        return Recording.from_dict(raw, source=str(path))

    def list_sessions(self) -> list[dict[str, Any]]:
        """Summaries, newest first. One unreadable file does not hide the rest."""
        if not self.directory.is_dir():
            return []
        summaries = []
        for path in self.directory.glob("*.json"):
            try:
                recording = self.load(path.stem)
            except HistoryError:
                continue
            summaries.append(
                {
                    "session_id": recording.session_id,
                    "profile_id": recording.profile_id,
                    "started_at": recording.started_at,
                    "ended_at": recording.ended_at,
                    "lines": len(recording.lines),
                    "hints": len(recording.hints),
                    "questions": len(recording.questions),
                    "user_notes": len(recording.user_notes),
                    "duration_s": round(duration(recording), 1),
                    "audio_bytes": _size(self.audio_dir(recording.session_id)),
                }
            )
        return sorted(summaries, key=lambda item: item["started_at"], reverse=True)

    def delete(self, session_id: str) -> None:
        """Remove a recording, audio included. Deleting has to be as easy as
        recording."""
        self._check_id(session_id)
        path = self.directory / f"{session_id}.json"
        audio = self.audio_dir(session_id)
        if not path.exists() and not audio.exists():
            raise HistoryError(f"no session {session_id!r}")
        with contextlib.suppress(FileNotFoundError):
            path.unlink()
        shutil.rmtree(audio, ignore_errors=True)

    def delete_audio(self, session_id: str) -> None:
        """Remove a session's audio and keep its transcript."""
        recording = self.load(session_id)
        audio = self.audio_dir(session_id)
        if recording.audio is None and not audio.exists():
            raise HistoryError(f"session {session_id!r} has no audio")
        shutil.rmtree(audio, ignore_errors=True)
        recording.audio = None
        self.save(recording)

    def disk(self) -> dict[str, int]:
        """Bytes the recordings take, and bytes free on their disk."""
        used = _size(self.directory)
        probe = self.directory if self.directory.is_dir() else self.directory.parent
        try:
            free = shutil.disk_usage(probe).free
        except OSError:
            free = 0
        return {"used_bytes": used, "free_bytes": free}

    @staticmethod
    def _check_id(session_id: str) -> None:
        if (
            "/" in session_id
            or "\\" in session_id
            or session_id in {"", ".", ".."}
        ):
            raise HistoryError(f"invalid session id {session_id!r}")


def duration(recording: Recording) -> float:
    """Seconds the session covers: to its last line, or the end of its audio."""
    end = max((line.t + line.dur for line in recording.lines), default=0.0)
    if recording.audio:
        end = max(end, float(recording.audio.get("t1", 0.0)))
    return end


def _size(path: Path) -> int:
    """Bytes under ``path``, 0 if it does not exist."""
    if path.is_file():
        return path.stat().st_size
    if not path.is_dir():
        return 0
    return sum(item.stat().st_size for item in path.rglob("*") if item.is_file())
