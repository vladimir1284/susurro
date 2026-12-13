"""Session recording and export.

Recording is the feature most at odds with the rest of the project: everything
else keeps a conversation on machines you own, and this one writes it down.
So the tests lean on the switch being off, on deletion working, and on the
console being told when recording is happening.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from core.session.history import (
    SCHEMA_VERSION,
    ContextNote,
    Hint,
    HistoryError,
    HistoryStore,
    Line,
    Question,
    Recording,
    UserNote,
    now,
    render_markdown,
)


def recording(**overrides) -> Recording:
    values = {
        "session_id": "2026-11-13T10-00-00Z",
        "profile_id": "en-technical-backend",
        "language": "en",
        "mode": "technical",
        "started_at": now(),
    }
    values.update(overrides)
    return Recording(**values)


class TestDisabledByDefault:
    def test_a_store_does_not_record_unless_asked(self, tmp_path: Path) -> None:
        # The project's whole argument is that a conversation stays on machines
        # you own. Recording every meeting unasked would undercut it.
        store = HistoryStore(tmp_path)
        assert store.enabled is False
        with pytest.raises(HistoryError, match="disabled"):
            store.save(recording())
        assert list(tmp_path.iterdir()) == []

    def test_listing_an_empty_directory_is_not_an_error(self, tmp_path: Path) -> None:
        assert HistoryStore(tmp_path / "absent", enabled=True).list_sessions() == []


class TestStorage:
    @pytest.fixture
    def store(self, tmp_path: Path) -> HistoryStore:
        return HistoryStore(tmp_path, enabled=True)

    def test_a_session_round_trips(self, store: HistoryStore) -> None:
        original = recording()
        original.lines.append(Line(lane="far", text="Why?", t=1.0, dur=1.0, seq=1))
        store.save(original)
        assert store.load(original.session_id).lines[0].text == "Why?"

    def test_sessions_are_listed_newest_first(self, store: HistoryStore) -> None:
        for started in ("2026-11-01T09:00:00+00:00", "2026-11-12T09:00:00+00:00"):
            store.save(
                recording(session_id=started.replace(":", "-"), started_at=started)
            )
        listed = [entry["started_at"] for entry in store.list_sessions()]
        assert listed == sorted(listed, reverse=True)

    def test_a_summary_carries_what_a_list_shows(self, store: HistoryStore) -> None:
        subject = recording()
        subject.lines.append(Line(lane="mic", text="x", t=0.0, dur=1.0, seq=1))
        store.save(subject)
        entry = store.list_sessions()[0]
        assert entry["lines"] == 1 and entry["hints"] == 0

    def test_one_unreadable_file_does_not_hide_the_rest(
        self, store: HistoryStore, tmp_path: Path
    ) -> None:
        store.save(recording())
        (tmp_path / "broken.json").write_text("{not json")
        assert len(store.list_sessions()) == 1

    def test_deleting_is_as_easy_as_recording(self, store: HistoryStore) -> None:
        store.save(recording())
        store.delete("2026-11-13T10-00-00Z")
        assert store.list_sessions() == []

    def test_deleting_something_absent_says_so(self, store: HistoryStore) -> None:
        with pytest.raises(HistoryError, match="no session"):
            store.delete("never-existed")

    @pytest.mark.parametrize("session_id", ["../escape", "a/b", "", ".", ".."])
    def test_ids_cannot_address_anything_outside_the_directory(
        self, store: HistoryStore, session_id: str
    ) -> None:
        with pytest.raises(HistoryError, match="invalid session id"):
            store.load(session_id)
        with pytest.raises(HistoryError, match="invalid session id"):
            store.delete(session_id)

    def test_an_interrupted_write_keeps_the_previous_recording(
        self, store: HistoryStore, tmp_path: Path, monkeypatch
    ) -> None:
        first = recording()
        first.lines.append(Line(lane="far", text="original", t=0.0, dur=1.0, seq=1))
        store.save(first)

        def explode(*args, **kwargs):
            raise OSError("disk full")

        monkeypatch.setattr("core.session.history.os.replace", explode)
        second = recording()
        second.lines.append(Line(lane="far", text="replacement", t=0.0, dur=1.0, seq=1))
        with pytest.raises(OSError):
            store.save(second)
        assert store.load(first.session_id).lines[0].text == "original"
        assert [path.name for path in tmp_path.iterdir()] == [
            f"{first.session_id}.json"
        ]

    def test_unicode_survives(self, store: HistoryStore) -> None:
        subject = recording(language="es")
        subject.lines.append(
            Line(lane="far", text="¿Por qué dejaste Camagüey?", t=0.0, dur=1.0, seq=1)
        )
        store.save(subject)
        assert "Camagüey" in store.load(subject.session_id).lines[0].text

    def test_the_file_is_readable_json(self, store: HistoryStore, tmp_path: Path) -> None:
        store.save(recording())
        written = json.loads((tmp_path / "2026-11-13T10-00-00Z.json").read_text())
        assert written["schema"] == SCHEMA_VERSION == 4
        assert written["profile_id"] == "en-technical-backend"

    def test_a_version_1_file_still_loads(
        self, store: HistoryStore, tmp_path: Path
    ) -> None:
        # Recordings made before questions existed have neither questions nor
        # notes. They must still open, export and list.
        raw = recording().to_dict()
        raw["schema"] = 1
        del raw["questions"], raw["notes"]
        (tmp_path / "old.json").write_text(json.dumps({**raw, "session_id": "old"}))
        loaded = store.load("old")
        assert loaded.questions == [] and loaded.notes == []
        assert store.list_sessions()[0]["questions"] == 0

    def test_a_corrupt_recording_is_refused_with_its_source(
        self, store: HistoryStore, tmp_path: Path
    ) -> None:
        (tmp_path / "half.json").write_text('{"session_id": "half"}')
        with pytest.raises(HistoryError, match="not a readable recording"):
            store.load("half")


class TestMarkdown:
    def test_an_empty_session_says_so(self) -> None:
        assert "Nothing was said" in render_markdown(recording())

    def test_speakers_are_named_not_laned(self) -> None:
        # "far" and "mic" are wire details. A transcript is read by a person.
        subject = recording()
        subject.lines.append(Line(lane="far", text="Their words", t=1.0, dur=1, seq=1))
        subject.lines.append(Line(lane="mic", text="My words", t=2.0, dur=1, seq=1))
        rendered = render_markdown(subject)
        assert "**Them:** Their words" in rendered
        assert "**You:** My words" in rendered

    def test_a_hint_follows_the_question_it_answered(self) -> None:
        # Read afterwards, what matters is which question a suggestion was for.
        subject = recording()
        subject.lines.append(Line(lane="far", text="First?", t=1.0, dur=1, seq=1))
        subject.lines.append(Line(lane="far", text="Second?", t=5.0, dur=1, seq=2))
        subject.hints.append(
            Hint(
                hint_id="h-1",
                trigger="speculative",
                mode="technical",
                text="- about the first",
                reason="complete",
                at=1.0,
            )
        )
        rendered = render_markdown(subject)
        assert rendered.index("about the first") < rendered.index("Second?")

    def test_metrics_appear_when_they_were_recorded(self) -> None:
        subject = recording()
        subject.hints.append(
            Hint(
                hint_id="h-1",
                trigger="manual",
                mode="technical",
                text="x",
                reason="complete",
                ttft_ms=740,
            )
        )
        assert "740 ms to first token" in render_markdown(subject)

    def test_a_multi_line_hint_stays_quoted(self) -> None:
        subject = recording()
        subject.hints.append(
            Hint(
                hint_id="h-1",
                trigger="manual",
                mode="conversational",
                text="- one\n- two\n",
                reason="complete",
            )
        )
        rendered = render_markdown(subject)
        assert "> - one" in rendered and "> - two" in rendered

    def test_an_unfinished_session_says_so_rather_than_lying(self) -> None:
        subject = recording(ended_at=None)
        subject.lines.append(Line(lane="far", text="x", t=0.0, dur=1, seq=1))
        assert "not recorded" in render_markdown(subject)


class TestQuestionsInTheExport:
    def subject(self) -> Recording:
        subject = recording()
        subject.lines += [
            Line(lane="far", text="Phase one is 40k.", t=1.0, dur=1.0, seq=1),
            Line(lane="mic", text="Understood.", t=5.0, dur=1.0, seq=2),
        ]
        subject.questions.append(
            Question(ask_id="q-1", question="How much was phase one?",
                     answer="40k.\n", reason="complete", at=1.0)
        )
        return subject

    def test_a_question_sits_after_the_line_it_followed(self) -> None:
        text = render_markdown(self.subject())
        assert text.index("Phase one is 40k.") < text.index("How much was phase one?")
        assert text.index("How much was phase one?") < text.index("Understood.")
        assert "> 40k." in text

    def test_a_cancelled_answer_says_so(self) -> None:
        subject = self.subject()
        subject.questions[0] = Question(
            ask_id="q-1", question="How much?", answer="", reason="cancelled", at=1.0
        )
        text = render_markdown(subject)
        assert "Answer (cancelled)" in text and "_(none)_" in text

    def test_notes_are_listed_with_the_lines_they_cover(self) -> None:
        subject = self.subject()
        subject.notes.append(ContextNote(text="- budget 40k", first=0, end=2))
        text = render_markdown(subject)
        assert "## Assistant notes" in text
        assert "Lines 1 to 2" in text and "- budget 40k" in text

    def test_questions_and_notes_survive_a_round_trip(self, tmp_path: Path) -> None:
        store = HistoryStore(tmp_path, enabled=True)
        subject = self.subject()
        subject.notes.append(ContextNote(text="- budget 40k", first=0, end=2))
        store.save(subject)
        loaded = store.load(subject.session_id)
        assert loaded.questions == subject.questions
        assert loaded.notes == subject.notes


class TestUserNotes:
    def test_they_round_trip(self, tmp_path: Path) -> None:
        store = HistoryStore(tmp_path, enabled=True)
        subject = recording()
        subject.user_notes.append(UserNote(note_id="n-1", text="fix RHI", t=75.0))
        store.save(subject)
        loaded = store.load(subject.session_id)
        assert loaded.user_notes == [UserNote(note_id="n-1", text="fix RHI", t=75.0)]
        assert store.list_sessions()[0]["user_notes"] == 1

    def test_an_older_file_loads_without_them(self, tmp_path: Path) -> None:
        raw = recording().to_dict()
        raw["schema"] = 2
        del raw["user_notes"]
        (tmp_path / "old.json").write_text(json.dumps(raw | {"session_id": "old"}))
        assert HistoryStore(tmp_path, enabled=True).load("old").user_notes == []

    def test_the_export_shows_a_note_where_it_was_typed_and_lists_them(self) -> None:
        subject = recording()
        subject.lines.append(Line(lane="far", text="First", t=10.0, dur=1, seq=1))
        subject.lines.append(Line(lane="far", text="Second", t=80.0, dur=1, seq=2))
        subject.user_notes.append(UserNote(note_id="n-1", text="fix RHI", t=75.0))
        rendered = render_markdown(subject)
        body = rendered.split("## Your notes")[0]
        assert body.index("First") < body.index("Note [1:15]") < body.index("Second")
        assert "- [1:15] fix RHI" in rendered.split("## Your notes")[1]

    def test_a_session_with_only_notes_is_not_empty(self) -> None:
        subject = recording()
        subject.user_notes.append(UserNote(note_id="n-1", text="fix RHI", t=3700.0))
        rendered = render_markdown(subject)
        assert "Nothing was said" not in rendered
        assert "[1:01:40]" in rendered


class TestRecordingFromTheConsole:
    def test_the_console_may_record_when_the_configuration_does_not(
        self, tmp_path: Path
    ) -> None:
        store = HistoryStore(tmp_path, from_console=True)
        assert store.default_level == "off"
        assert store.writable
        store.save(recording())
        assert len(store.list_sessions()) == 1

    @pytest.mark.parametrize(
        ("enabled", "audio", "level"),
        [(False, False, "off"), (False, True, "off"), (True, False, "transcript"),
         (True, True, "audio")],
    )
    def test_the_default_level(self, tmp_path: Path, enabled, audio, level) -> None:
        assert HistoryStore(tmp_path, enabled, audio=audio).default_level == level


class TestAudio:
    @pytest.fixture
    def store(self, tmp_path: Path) -> HistoryStore:
        return HistoryStore(tmp_path, enabled=True)

    def with_audio(self, store: HistoryStore) -> Recording:
        subject = recording(audio={"lanes": ["mic", "far"], "rate": 16000, "t0": 0.0,
                                   "t1": 61.5, "bytes": 88})
        store.save(subject)
        folder = store.audio_dir(subject.session_id)
        folder.mkdir()
        (folder / "mic.wav").write_bytes(b"\0" * 44)
        (folder / "far.wav").write_bytes(b"\0" * 44)
        return subject

    def test_it_round_trips(self, store: HistoryStore) -> None:
        subject = self.with_audio(store)
        assert store.load(subject.session_id).audio == subject.audio

    def test_a_schema_3_file_has_none(self, store: HistoryStore, tmp_path: Path) -> None:
        raw = recording().to_dict()
        raw["schema"] = 3
        del raw["audio"]
        (tmp_path / "old.json").write_text(json.dumps(raw | {"session_id": "old"}))
        assert store.load("old").audio is None

    def test_the_listing_says_how_long_and_how_big(self, store: HistoryStore) -> None:
        self.with_audio(store)
        entry = store.list_sessions()[0]
        assert entry["duration_s"] == 61.5
        assert entry["audio_bytes"] == 88

    def test_deleting_a_session_deletes_its_audio(self, store: HistoryStore) -> None:
        subject = self.with_audio(store)
        store.delete(subject.session_id)
        assert not store.audio_dir(subject.session_id).exists()
        assert store.list_sessions() == []

    def test_the_audio_can_go_and_the_transcript_stay(self, store: HistoryStore) -> None:
        subject = self.with_audio(store)
        store.delete_audio(subject.session_id)
        assert not store.audio_dir(subject.session_id).exists()
        assert store.load(subject.session_id).audio is None
        assert store.list_sessions()[0]["audio_bytes"] == 0

    def test_deleting_audio_that_is_not_there_says_so(self, store: HistoryStore) -> None:
        store.save(recording())
        with pytest.raises(HistoryError, match="no audio"):
            store.delete_audio(recording().session_id)

    def test_the_audio_folder_name_is_checked(self, store: HistoryStore) -> None:
        with pytest.raises(HistoryError):
            store.audio_dir("..")

    def test_disk_usage_counts_the_audio(self, store: HistoryStore) -> None:
        self.with_audio(store)
        disk = store.disk()
        assert disk["used_bytes"] >= 88
        assert disk["free_bytes"] > 0
