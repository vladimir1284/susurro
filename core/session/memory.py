"""What the assistant remembers of a long conversation.

A question asked an hour into a meeting needs two things: what was just said,
word for word, and the gist of everything before it. The whole transcript does
not fit the model's context (an hour of speech is tens of thousands of
characters against a 16k-token window), and the hint window
(``Core.hint_window``) solves the same problem by forgetting. A question cannot
forget: "what did they say about the budget at the start?" is the kind of thing
it will be asked.

So the transcript is kept in two parts:

* **Notes.** Short summaries of closed blocks of the conversation, oldest
  first. A note is written once and never edited.
* **Literal.** Every line after the last summarized block, verbatim.

When the literal part grows past ``compact_chars``, its oldest
``block_chars`` (whole lines, never fewer than one) become a job for the
model to summarize. The answer is applied as a new note, and the lines it
covers leave the literal part. When the notes themselves pass
``notes_chars``, two neighbouring notes become a job to merge into one: the
oldest pair at the same level, like the carries of a binary counter.

Why pairs of the same level: every merge is a summary of a summary, and loses
something. Merging "the oldest notes" instead put the same, already merged note
through every merge -- with notes over budget, that is after every block -- and
on a measured run (``bench/ask_eval.py``) the oldest facts were gone after a
handful of merges. Same-level pairs put each line through about log2(n) merges.

Why notes are appended rather than one running summary rewritten each time:
the prompt is append-only (``docs/architecture/inference.md``). A single
summary that is rewritten moves every token after it and costs a full
re-prefill on every compaction; appended notes leave the prefix alone, and a
compaction costs one cache miss from the point where the literal block used to
be. Merging notes does rewrite the prefix, and is meant to be rare: with the
defaults, notes of the 600-1400 characters measured on gemma-4-E2B, and an
estimated ~900 characters of speech a minute, the first merge comes after
about an hour and a half.

Pure: no model, no clock, no I/O. The core decides when a job runs; this module
only says what the job is and whether its answer still applies. A job is
stale, and its answer ignored, if anything it was based on changed while the
model was working -- which is why a job carries the positions it was cut at.

The defaults are sized for a 16k-token context (``--ctx-size 16384``), measured
with the gemma-4-E2B tokenizer on Spanish (3.7 characters a token for speech,
4.2 for notes): notes at their budget are ~4800 tokens, the literal part
~2200, the test profile's system message 561. The worst prompt, with the
literal part at its cap and three earlier exchanges, is about 11k tokens. The
notes budget is held below what 16k would take because a question with a cold
cache prefills all of it, at ~600 tokens a second on the reference Mac: about
12.5 s for the normal worst case, inside the 15 s first-token deadline. A much
longer profile has less room. How much speech a minute is, is an estimate.
"""

from __future__ import annotations

from dataclasses import dataclass, field

#: Literal characters past which the oldest block is summarized.
COMPACT_CHARS = 8000
#: How much of the literal part one note covers.
BLOCK_CHARS = 4000
#: Characters of notes past which two of them are merged into one.
NOTES_CHARS = 20000
#: Literal characters a question is ever given. Only reached when compaction
#: keeps failing (the model is down, or too slow to keep up); the oldest lines
#: are then left out of the question, and the prompt says so.
LITERAL_CAP_CHARS = 16000


def _size(lines: list[str] | tuple[str, ...]) -> int:
    return sum(len(line) + 1 for line in lines)


@dataclass(frozen=True, slots=True)
class Note:
    text: str
    #: Transcript lines this note covers, as indices: ``[first, end)``.
    first: int
    end: int
    #: 1 for a summary of transcript lines, 2 and up for a merge of notes.
    level: int = 1


@dataclass(frozen=True, slots=True)
class Job:
    """One thing for the model to summarize.

    ``kind`` is ``"block"`` (summarize ``lines``) or ``"merge"`` (merge
    ``notes`` into one).

    There is deliberately no "previous note, for context" in a block job. It
    was there, and a 2B model copied it into the new note instead of
    summarizing the block: on the measured run the facts of a whole block were
    lost that way, and 11 of 16 questions were answered instead of 16.
    """

    kind: str
    lines: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()
    #: Where the job was cut, so ``apply`` can tell a stale answer.
    start: int = 0
    end: int = 0
    note_count: int = 0
    #: For a merge: index of the first of the two notes.
    first_note: int = 0
    #: The memory's ``epoch`` when the job was cut. A reset between cutting
    #: and applying (the session stopped and another started) makes it stale
    #: even when the positions happen to match.
    epoch: int = 0


@dataclass(frozen=True, slots=True)
class View:
    """What a question is given."""

    notes: tuple[str, ...]
    literal: tuple[str, ...]
    #: Whether literal lines were left out because compaction fell behind.
    omitted: bool


@dataclass
class ConversationMemory:
    compact_chars: int = COMPACT_CHARS
    block_chars: int = BLOCK_CHARS
    notes_chars: int = NOTES_CHARS
    literal_cap_chars: int = LITERAL_CAP_CHARS

    lines: list[str] = field(default_factory=list)
    notes: list[Note] = field(default_factory=list)
    #: First transcript line not covered by a note.
    literal_start: int = 0
    epoch: int = 0

    def add(self, line: str) -> None:
        self.lines.append(line)

    def reset(self) -> None:
        self.lines.clear()
        self.notes.clear()
        self.literal_start = 0
        self.epoch += 1

    @property
    def literal(self) -> list[str]:
        return self.lines[self.literal_start:]

    def literal_chars(self) -> int:
        return _size(self.literal)

    def notes_size(self) -> int:
        return sum(len(note.text) + 1 for note in self.notes)

    # -- jobs ------------------------------------------------------------------ #

    def pending(self) -> Job | None:
        """The next job, or None when nothing needs summarizing.

        Merging comes first: notes over their budget are the part of the prompt
        that never shrinks by itself.
        """
        if self.notes_chars > 0 and len(self.notes) >= 2 and (
            self.notes_size() > self.notes_chars
        ):
            first = next(
                (
                    i for i in range(len(self.notes) - 1)
                    if self.notes[i].level == self.notes[i + 1].level
                ),
                0,
            )
            pair = self.notes[first : first + 2]
            return Job(
                kind="merge",
                notes=tuple(note.text for note in pair),
                note_count=len(self.notes),
                first_note=first,
                start=pair[0].first,
                end=pair[1].end,
                epoch=self.epoch,
            )
        if self.compact_chars <= 0 or self.literal_chars() <= self.compact_chars:
            return None
        # Whole lines from the oldest, up to the block size, but always at least
        # one -- a single line longer than the block still has to go somewhere --
        # and never the last line: the newest speech stays literal.
        last = len(self.lines) - 1
        end, size = self.literal_start, 0
        while end < last and (end == self.literal_start or (
            size + len(self.lines[end]) + 1 <= self.block_chars
        )):
            size += len(self.lines[end]) + 1
            end += 1
        if end == self.literal_start:
            return None
        return Job(
            kind="block",
            lines=tuple(self.lines[self.literal_start:end]),
            start=self.literal_start,
            end=end,
            note_count=len(self.notes),
            epoch=self.epoch,
        )

    def apply(self, job: Job, text: str) -> bool:
        """Store the model's answer to ``job``. False if the job went stale.

        An empty answer is refused too: a note that says nothing would replace
        lines that said something.
        """
        text = text.strip()
        if not text or job.epoch != self.epoch:
            return False
        if job.kind == "block":
            if job.start != self.literal_start or job.note_count != len(self.notes):
                return False
            if job.end > len(self.lines):
                return False
            self.notes.append(Note(text=text, first=job.start, end=job.end, level=1))
            self.literal_start = job.end
            return True
        if job.kind == "merge":
            if job.note_count != len(self.notes):
                return False
            merged = self.notes[job.first_note : job.first_note + 2]
            if len(merged) != 2 or (merged[0].first, merged[1].end) != (job.start, job.end):
                return False
            note = Note(
                text=text,
                first=job.start,
                end=job.end,
                level=max(n.level for n in merged) + 1,
            )
            self.notes[job.first_note : job.first_note + 2] = [note]
            return True
        return False

    # -- what a question sees -------------------------------------------------- #

    def view(self) -> View:
        """Notes and literal lines for a question, capped.

        The cap only bites when compaction has fallen behind. Lines are dropped
        from the view, not from memory: a later compaction still summarizes
        them.
        """
        literal = self.literal
        omitted = False
        if self.literal_cap_chars > 0:
            size = _size(literal)
            drop = 0
            while size > self.literal_cap_chars and drop < len(literal) - 1:
                size -= len(literal[drop]) + 1
                drop += 1
            if drop:
                literal = literal[drop:]
                omitted = True
        return View(
            notes=tuple(note.text for note in self.notes),
            literal=tuple(literal),
            omitted=omitted,
        )
