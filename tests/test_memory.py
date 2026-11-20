"""The assistant's memory of a long conversation (``core.session.memory``).

Pure, so the rules are pinned down here with exact sizes rather than through
the server. The property that matters most: notes are only ever appended (or,
rarely, the oldest merged), so the start of the question prompt stays the same
from one compaction to the next.
"""

from __future__ import annotations

from core.session.memory import ConversationMemory


def line(n: int, width: int = 99) -> str:
    """A transcript line exactly ``width`` characters long (100 with newline)."""
    head = f"them: {n:04d} "
    return head + "x" * (width - len(head))


def memory(**kwargs) -> ConversationMemory:
    defaults = dict(compact_chars=1000, block_chars=500, notes_chars=0,
                    literal_cap_chars=0)
    return ConversationMemory(**{**defaults, **kwargs})


def fill(mem: ConversationMemory, count: int, start: int = 0) -> None:
    for n in range(start, start + count):
        mem.add(line(n))


class TestWhenToCompact:
    def test_nothing_to_do_under_the_threshold(self) -> None:
        mem = memory()
        fill(mem, 10)  # exactly 1000 characters
        assert mem.pending() is None

    def test_the_oldest_block_is_cut_past_the_threshold(self) -> None:
        mem = memory()
        fill(mem, 11)
        job = mem.pending()
        assert job is not None and job.kind == "block"
        # Five lines of 100 characters fill the 500-character block exactly.
        assert job.lines == tuple(line(n) for n in range(5))
        assert (job.start, job.end) == (0, 5)

    def test_a_block_is_never_empty_even_for_one_long_line(self) -> None:
        mem = memory()
        mem.add("them: " + "y" * 2000)
        mem.add(line(1))
        job = mem.pending()
        assert job is not None and len(job.lines) == 1

    def test_the_newest_line_is_never_summarized(self) -> None:
        # The line that was just said is what a question is most likely about.
        mem = memory()
        mem.add("them: " + "y" * 2000)
        assert mem.pending() is None

    def test_zero_turns_compaction_off(self) -> None:
        mem = memory(compact_chars=0)
        fill(mem, 100)
        assert mem.pending() is None


class TestApplying:
    def test_a_note_replaces_its_lines_in_the_literal_part(self) -> None:
        mem = memory()
        fill(mem, 11)
        job = mem.pending()
        assert mem.apply(job, "  budget agreed at 40k  ")
        assert [note.text for note in mem.notes] == ["budget agreed at 40k"]
        assert mem.literal == [line(n) for n in range(5, 11)]
        # The transcript itself is untouched: the recording still has it all.
        assert len(mem.lines) == 11

    def test_notes_are_appended_never_rewritten(self) -> None:
        mem = memory()
        fill(mem, 11)
        mem.apply(mem.pending(), "first")
        fill(mem, 10, start=11)
        mem.apply(mem.pending(), "second")
        assert [note.text for note in mem.notes] == ["first", "second"]
        assert mem.notes[1].first == mem.notes[0].end

    def test_a_block_job_carries_only_its_own_lines(self) -> None:
        # Giving the model the previous note "for continuity" made it copy that
        # note instead of summarizing the block (bench/ask_eval.py, 11 of 16
        # questions answered with it, 16 of 16 without).
        mem = memory()
        fill(mem, 11)
        mem.apply(mem.pending(), "Ana is the buyer")
        fill(mem, 10, start=11)
        job = mem.pending()
        assert job.notes == ()
        assert all("Ana" not in line for line in job.lines)

    def test_an_empty_answer_is_refused(self) -> None:
        # A note that says nothing must not replace lines that said something.
        mem = memory()
        fill(mem, 11)
        assert not mem.apply(mem.pending(), "   ")
        assert mem.notes == [] and mem.literal_start == 0

    def test_a_job_applied_twice_is_stale_the_second_time(self) -> None:
        mem = memory()
        fill(mem, 11)
        job = mem.pending()
        assert mem.apply(job, "once")
        assert not mem.apply(job, "twice")
        assert len(mem.notes) == 1

    def test_a_job_from_before_a_reset_is_stale(self) -> None:
        # Same positions, different session: the epoch is what tells them apart.
        mem = memory()
        fill(mem, 11)
        job = mem.pending()
        mem.reset()
        fill(mem, 11)
        assert not mem.apply(job, "from the last call")
        assert mem.notes == []

    def test_lines_arriving_while_the_model_works_do_not_make_it_stale(self) -> None:
        mem = memory()
        fill(mem, 11)
        job = mem.pending()
        fill(mem, 3, start=11)
        assert mem.apply(job, "note")
        assert mem.literal[-1] == line(13)


def four_notes() -> ConversationMemory:
    """Four notes of 11 characters each, built with merging off."""
    mem = memory()
    for n in range(4):
        fill(mem, 11, start=len(mem.lines))
        assert mem.apply(mem.pending(), f"note-{n}-zzz")
    return mem


class TestMerging:
    def test_notes_over_budget_merge_oldest_half_first(self) -> None:
        mem = four_notes()
        mem.notes_chars = 25
        # Four notes of 11 characters (+1) = 48 > 25: merge before anything else.
        job = mem.pending()
        assert job.kind == "merge"
        assert job.notes == ("note-0-zzz", "note-1-zzz")

    def test_a_merge_keeps_the_lines_it_covers(self) -> None:
        mem = four_notes()
        mem.notes_chars = 25
        first, second = mem.notes[0], mem.notes[1]
        assert mem.apply(mem.pending(), "merged")
        merged = mem.notes[0]
        assert merged.text == "merged"
        assert (merged.first, merged.end) == (first.first, second.end)
        assert merged.level == 2
        assert [n.text for n in mem.notes[1:]] == ["note-2-zzz", "note-3-zzz"]

    def test_same_level_pairs_merge_first_like_a_binary_counter(self) -> None:
        # Merging "the oldest notes" put the same merged note through every
        # merge, and the oldest facts were summarized away. A pair of equal
        # level is merged instead, so each line goes through ~log2(n) merges.
        mem = four_notes()
        mem.notes_chars = 25
        assert mem.apply(mem.pending(), "m01")  # notes 0+1 -> level 2
        job = mem.pending()
        assert job.notes == ("note-2-zzz", "note-3-zzz")
        assert mem.apply(job, "m23")
        assert [(n.text, n.level) for n in mem.notes] == [("m01", 2), ("m23", 2)]
        mem.notes_chars = 5  # the short merged notes fit 25; force the next merge
        job = mem.pending()
        assert job.notes == ("m01", "m23")
        assert mem.apply(job, "m0123")
        assert [(n.text, n.level) for n in mem.notes] == [("m0123", 3)]

    def test_without_an_equal_pair_the_oldest_two_merge(self) -> None:
        mem = four_notes()
        mem.notes_chars = 5
        for text in ("m01", "m23", "m0123"):
            assert mem.apply(mem.pending(), text)
        fill(mem, 11, start=len(mem.lines))
        mem.notes_chars = 0
        assert mem.apply(mem.pending(), "note-4")
        mem.notes_chars = 5
        job = mem.pending()
        assert job.notes == ("m0123", "note-4")

    def test_a_merge_goes_stale_when_the_notes_change(self) -> None:
        mem = four_notes()
        mem.notes_chars = 25
        job = mem.pending()
        mem.notes.pop()
        assert not mem.apply(job, "merged")

    def test_one_note_is_never_merged_with_itself(self) -> None:
        mem = memory(notes_chars=1)
        fill(mem, 11)
        mem.apply(mem.pending(), "a long note that is over budget alone")
        job = mem.pending()
        assert job is None or job.kind == "block"


class TestWhatAQuestionSees:
    def test_notes_then_literal(self) -> None:
        mem = memory()
        fill(mem, 11)
        mem.apply(mem.pending(), "gist")
        view = mem.view()
        assert view.notes == ("gist",)
        assert view.literal == tuple(line(n) for n in range(5, 11))
        assert not view.omitted

    def test_the_cap_drops_oldest_literal_lines_and_says_so(self) -> None:
        # Only reached when compaction is failing. The question still works,
        # with less context, and the model is told something is missing.
        mem = memory(compact_chars=0, literal_cap_chars=300)
        fill(mem, 10)
        view = mem.view()
        assert view.literal == tuple(line(n) for n in range(7, 10))
        assert view.omitted
        # The lines are still in memory for a later compaction.
        assert len(mem.literal) == 10

    def test_the_last_line_survives_the_cap(self) -> None:
        mem = memory(compact_chars=0, literal_cap_chars=10)
        mem.add("them: " + "y" * 500)
        assert len(mem.view().literal) == 1

    def test_an_hour_fits_with_the_defaults(self) -> None:
        # About an hour of speech at ~900 characters a minute, compacted into
        # notes of 900 characters (measured notes were 700-1100). An estimate of the shape, not of a model:
        # what this pins down is that the question prompt stays bounded.
        mem = ConversationMemory()
        for n in range(540):  # 540 lines x 100 = 54k characters
            mem.add(line(n))
            while (job := mem.pending()) is not None:
                mem.apply(job, "n" * 900)
        view = mem.view()
        assert sum(len(t) + 1 for t in view.notes) <= mem.notes_chars + 901
        assert sum(len(t) + 1 for t in view.literal) <= mem.compact_chars
        assert not view.omitted
