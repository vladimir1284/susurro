"""The question benchmark's scoring and its fixture.

The fixture test matters most: a question whose answer is not in the transcript
would score every model wrong, and a trap question whose subject is in it would
score a correct answer wrong.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from bench.ask_eval import admits_ignorance, mentions, normalize, satisfies, score

FIXTURES = Path(__file__).resolve().parent.parent / "bench" / "fixtures"
SPEC = json.loads((FIXTURES / "ask_meeting_es.json").read_text(encoding="utf-8"))
TRANSCRIPT = (FIXTURES / SPEC["transcript"]).read_text(encoding="utf-8")


class TestScoring:
    def test_accents_case_and_thousands_separators_are_ignored(self) -> None:
        assert normalize("Treinta y OCHO mil, 38.000 €, campaña") == (
            "treinta y ocho mil, 38000 €, campana"
        )

    def test_a_number_matches_only_as_a_whole(self) -> None:
        assert mentions("son 38.000 euros", "38000")
        assert not mentions("son 138000 euros", "38000")
        assert not mentions("38000", "38")

    def test_every_group_must_be_met(self) -> None:
        expect = [["correo", "email"], ["sms"]]
        assert satisfies("Por correo y SMS.", expect)
        assert not satisfies("Por correo.", expect)

    def test_a_trap_wants_the_model_to_say_it_was_not_said(self) -> None:
        trap = {"trap": True}
        assert score(trap, "No se mencionó en la reunión.")
        assert not score(trap, "Usan SAP.")
        assert admits_ignorance("Eso no se habló.")


class TestFixture:
    @pytest.mark.parametrize(
        "question", [q for q in SPEC["questions"] if not q.get("trap")], ids=lambda q: q["id"]
    )
    def test_every_answer_is_in_the_transcript(self, question: dict) -> None:
        assert satisfies(TRANSCRIPT, question["expect"])

    def test_trap_subjects_are_never_mentioned(self) -> None:
        text = normalize(TRANSCRIPT)
        for word in ("erp", "empleado", "trabajadores", "plantilla"):
            assert not mentions(text, word), word

    def test_every_line_has_a_speaker(self) -> None:
        for line in TRANSCRIPT.splitlines():
            if line.strip():
                assert line.startswith(("them: ", "me: ")), line
