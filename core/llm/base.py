"""Hint generation interface.

The shape of this interface is dictated by one constraint from
``docs/architecture/inference.md``: the prompt must be **append-only**, so that
the static preamble is prefilled once per session and every hint afterwards
only pays for the new transcript lines.

Hence two separate calls rather than one:

``prefill(preamble, language)``
    Once, at ``session.start``. Expensive. Its KV cache is retained. What it
    processes must be exactly the start of what every ``stream`` call sends, in
    that session's language: a prefix cache matches from the first token.
``stream(context)``
    Per hint. Appends the transcript delta and generates.

A backend that re-processes the preamble on every ``stream`` call is correct but
useless: it turns a sub-second hint into a multi-second one. The fake backend
counts prefills so tests can assert the server is not doing that.

``Assistant`` is the second interface, for questions typed into the console.
It is separate because a question is not a hint: it is asked on purpose, it can
be about anything said in the last hour, and it has seconds rather than a
glance to be read in. It also does the summarizing that keeps an hour of
conversation inside the model's context (``core.session.memory``). Both of its
calls start with the same system message as a hint, so a model server with one
cache slot reuses the prefilled preamble whichever of the three ran last.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

from core.protocol import Language, Mode


@dataclass(frozen=True, slots=True)
class HintContext:
    """Everything the model is given for one hint.

    ``transcript`` holds only committed lines, oldest first. Partials never
    appear here: they are revised on every recognizer pass, and revising text
    already in the prompt is what invalidates the prefix cache.
    """

    mode: Mode
    language: Language
    transcript: tuple[str, ...] = field(default=())


@runtime_checkable
class HintGenerator(Protocol):
    async def prefill(self, preamble: str, language: Language) -> None:
        """Process the static context once and keep its cache.

        ``language`` is the session's. The mode is deliberately not a
        parameter: a hint may ask for a different mode than the session's, so
        nothing mode-specific can be part of the cached prefix.
        """
        ...

    def stream(self, context: HintContext) -> AsyncIterator[str]:
        """Yield hint text as it is produced.

        Streaming rather than returning is not a nicety. At the token rates a
        small machine sustains, a complete hint takes seconds; the user has to
        be able to start reading the first line while the rest arrives.
        """
        ...


@dataclass(frozen=True, slots=True)
class AskContext:
    """Everything the model is given for one question.

    ``notes`` summarize the oldest part of the conversation, ``transcript`` is
    everything since, verbatim. ``omitted`` says lines between the two were
    left out because summarizing fell behind; the model is told, so that it
    does not answer as if it had heard everything. ``exchanges`` are the last
    few questions and their answers, oldest first, so a follow-up ("and how
    much was that?") has something to follow.
    """

    language: Language
    question: str
    notes: tuple[str, ...] = field(default=())
    transcript: tuple[str, ...] = field(default=())
    omitted: bool = False
    exchanges: tuple[tuple[str, str], ...] = field(default=())


@dataclass(frozen=True, slots=True)
class SummaryRequest:
    """One compaction job for the model.

    ``kind`` is ``"block"`` (summarize ``lines``) or ``"merge"`` (merge
    ``notes`` into one).
    """

    language: Language
    kind: str
    lines: tuple[str, ...] = field(default=())
    notes: tuple[str, ...] = field(default=())


@runtime_checkable
class Assistant(Protocol):
    def answer(self, context: AskContext) -> AsyncIterator[str]:
        """Yield the answer to a typed question as it is produced."""
        ...

    def summarize(self, request: SummaryRequest) -> AsyncIterator[str]:
        """Yield a note as it is produced.

        Streamed even though nobody reads it live. A summary is cancelled
        whenever a hint or a question needs the model, and a streaming request
        is the kind a model server can notice was abandoned and stop working
        on. Whether llama.cpp's server on the reference Mac actually stops is
        not verified.
        """
        ...
