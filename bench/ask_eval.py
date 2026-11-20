"""What do typed questions remember of a long call?

Feeds a transcript, line by line, into the assistant's memory
(``core.session.memory``), lets the real model summarize whenever a summary is
due, then asks scripted questions with known answers at the end. Each question
is asked twice:

``memory``
    What the core does: notes on the oldest part, the rest word for word.
``window``
    What a hint sees: the last ``transcript_budget_chars`` of transcript, no
    notes. The baseline the notes have to beat; it simply forgets.

Per question it reports whether the expected facts are in the answer, and
whether they were in the notes or the literal part at all -- so a wrong
answer can be told apart from a fact the summary dropped.

Text only, on purpose: no recognizer, so the summaries are measured without
speech errors on top. Summaries run back to back as soon as they are due; a real
call interleaves them with hints, which changes when they run, not what they
say.

    python -m bench.ask_eval --base-url http://127.0.0.1:8080 \\
        --compact-chars 8000 --block-chars 4000 --notes-chars 20000 \\
        --out bench/results/ask-eval.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import time
import unicodedata
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from core.llm.base import AskContext, SummaryRequest
from core.llm.openai_compat import OpenAICompatGenerator
from core.session.memory import ConversationMemory
from core.session.profiles import ProfileStore

FIXTURES = Path(__file__).parent / "fixtures"
PROFILES = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "profiles"

#: How an answer says it does not know. Normalized (lower case, no accents).
NOT_SAID = (
    "no se menciono", "no se mencionaron", "no se menciona", "no se dijo",
    "no se hablo", "no se habla", "no se indico", "no se indica",
    "no se especifico", "no aparece", "no hay informacion", "no se sabe",
    "no se comento", "not mentioned",
)


def normalize(text: str) -> str:
    """Lower case, no accents, digits joined across thousands separators."""
    text = unicodedata.normalize("NFD", text.lower())
    text = "".join(c for c in text if unicodedata.category(c) != "Mn")
    return re.sub(r"(?<=\d)[.\s](?=\d{3}\b)", "", text)


def mentions(text: str, keyword: str) -> bool:
    keyword = normalize(keyword)
    return re.search(rf"(?<![\w]){re.escape(keyword)}(?![\w])", normalize(text)) is not None


def satisfies(text: str, expect: list[list[str]]) -> bool:
    """Every group has at least one of its alternatives in the text."""
    return all(any(mentions(text, word) for word in group) for group in expect)


def admits_ignorance(text: str) -> bool:
    norm = normalize(text)
    return any(phrase in norm for phrase in NOT_SAID)


def score(question: dict[str, Any], answer: str) -> bool:
    if question.get("trap"):
        return admits_ignorance(answer)
    return satisfies(answer, question["expect"])


@dataclass
class Summary:
    kind: str
    lines: int
    notes_in: int
    seconds: float
    chars: int
    text: str


@dataclass
class Answer:
    condition: str
    text: str
    correct: bool
    stale: bool
    ttft_ms: int | None
    seconds: float


@dataclass
class Result:
    id: str
    question: str
    in_notes: bool | None
    in_literal: bool | None
    answers: list[Answer] = field(default_factory=list)


async def collect(stream) -> tuple[str, int | None, float]:
    started = time.perf_counter()
    first: int | None = None
    parts: list[str] = []
    async for chunk in stream:
        if first is None:
            first = round((time.perf_counter() - started) * 1000)
        parts.append(chunk)
    return "".join(parts), first, time.perf_counter() - started


async def run(args: argparse.Namespace) -> dict[str, Any]:
    spec = json.loads(Path(args.questions).read_text(encoding="utf-8"))
    transcript_path = Path(args.questions).parent / spec["transcript"]
    lines = [
        line.strip()
        for line in transcript_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    profile = ProfileStore(PROFILES).load(spec["profile"])
    language = profile.language

    generator = OpenAICompatGenerator(base_url=args.base_url, timeout_s=args.timeout)
    memory = ConversationMemory(
        compact_chars=args.compact_chars,
        block_chars=args.block_chars,
        notes_chars=args.notes_chars,
        literal_cap_chars=args.literal_cap_chars,
    )
    summaries: list[Summary] = []
    try:
        await generator.prefill(profile.preamble(), language)
        for line in lines:
            memory.add(line)
            while (job := memory.pending()) is not None:
                request = SummaryRequest(
                    language=language, kind=job.kind, lines=job.lines,
                    notes=job.notes,
                )
                text, _, seconds = await collect(generator.summarize(request))
                if not memory.apply(job, text):
                    raise RuntimeError(f"summary not applied ({job.kind}): {text!r}")
                summaries.append(Summary(
                    kind=job.kind, lines=len(job.lines), notes_in=len(job.notes),
                    seconds=round(seconds, 2), chars=len(text), text=text.strip(),
                ))
                print(f"  {job.kind}: {len(job.lines) or len(job.notes)} in, "
                      f"{len(text)} chars out, {seconds:.1f}s", flush=True)

        view = memory.view()
        notes_text = "\n".join(view.notes)
        literal_text = "\n".join(view.literal)
        window: list[str] = []
        size = 0
        for line in reversed(lines):
            if size + len(line) + 1 > args.window_chars and window:
                break
            window.insert(0, line)
            size += len(line) + 1

        results: list[Result] = []
        for question in spec["questions"]:
            trap = bool(question.get("trap"))
            result = Result(
                id=question["id"],
                question=question["q"],
                in_notes=None if trap else satisfies(notes_text, question["expect"]),
                in_literal=None if trap else satisfies(literal_text, question["expect"]),
            )
            contexts = {
                "memory": AskContext(language=language, question=question["q"],
                                     notes=view.notes, transcript=view.literal,
                                     omitted=view.omitted),
                "window": AskContext(language=language, question=question["q"],
                                     transcript=tuple(window)),
            }
            for condition, context in contexts.items():
                text, ttft, seconds = await collect(generator.answer(context))
                stale = any(mentions(text, word) for word in question.get("stale", []))
                result.answers.append(Answer(
                    condition=condition, text=text.strip(), correct=score(question, text),
                    stale=stale, ttft_ms=ttft, seconds=round(seconds, 2),
                ))
            marks = " ".join(
                f"{a.condition}={'ok' if a.correct else 'NO'}" for a in result.answers
            )
            print(f"  {result.id}: {marks}", flush=True)
            results.append(result)
    finally:
        await generator.aclose()

    totals = {
        condition: sum(
            a.correct for r in results for a in r.answers if a.condition == condition
        )
        for condition in ("memory", "window")
    }
    return {
        "label": args.label,
        "base_url": args.base_url,
        "transcript_chars": sum(len(line) + 1 for line in lines),
        "lines": len(lines),
        "settings": {
            "compact_chars": args.compact_chars, "block_chars": args.block_chars,
            "notes_chars": args.notes_chars, "literal_cap_chars": args.literal_cap_chars,
            "window_chars": args.window_chars,
        },
        "notes": [asdict(note) for note in memory.notes],
        "literal_lines": len(memory.literal),
        "summaries": [asdict(s) for s in summaries],
        "questions": len(results),
        "correct": totals,
        "results": [asdict(r) for r in results],
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="bench.ask_eval", description=__doc__.split("\n")[0])
    parser.add_argument("--base-url", default="http://127.0.0.1:8080")
    parser.add_argument("--questions", default=str(FIXTURES / "ask_meeting_es.json"))
    parser.add_argument("--label", default="")
    parser.add_argument("--compact-chars", type=int, default=8000)
    parser.add_argument("--block-chars", type=int, default=4000)
    parser.add_argument("--notes-chars", type=int, default=20000)
    parser.add_argument("--literal-cap-chars", type=int, default=16000)
    parser.add_argument("--window-chars", type=int, default=12000,
                        help="baseline: what a hint carries (transcript_budget_chars)")
    parser.add_argument("--timeout", type=float, default=120.0)
    parser.add_argument("--out", type=Path, required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    report = asyncio.run(run(args))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"correct of {report['questions']}: {report['correct']}  -> {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
