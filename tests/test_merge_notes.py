"""bench.merge_notes: the user's notes placed in an offline transcript."""

from __future__ import annotations

from pathlib import Path

import pytest

from bench.merge_notes import estimate_offset, notes_from_file, recorded_offset, render
from core.session.history import Recording, UserNote

LIVE = [
    {"lane": "far", "text": "Abre el fichero de Camagüey y mira el corte", "t": 10.0},
    {"lane": "mic", "text": "Ya lo tengo abierto aquí en la pantalla", "t": 20.0},
    {"lane": "far", "text": "Sí", "t": 25.0},
]
OFFLINE = [
    {"lane": "far", "text": "Abre el fichero de Camagüey y mira el corte.", "t": 180.4},
    {"lane": "mic", "text": "Ya lo tengo abierto aquí en la pantalla.", "t": 190.0},
    {"lane": "far", "text": "Sí.", "t": 300.0},
]


def test_the_offset_comes_from_matching_lines() -> None:
    offset, matched = estimate_offset(LIVE, OFFLINE)
    # "Sí" is too short to trust and is left out.
    assert matched == 2
    assert offset == pytest.approx(170.2)


def test_no_match_asks_for_an_offset() -> None:
    with pytest.raises(SystemExit, match="--offset"):
        estimate_offset(LIVE, [{"lane": "far", "text": "otra cosa", "t": 1.0}])


def test_notes_from_a_file(tmp_path: Path) -> None:
    path = tmp_path / "notas.md"
    path.write_text("1:15 revisar el RHI\n\n1:02:03 color de la paleta\nsin hora\n")
    notes = notes_from_file(path)
    assert [(n.text, n.t) for n in notes] == [
        ("revisar el RHI", 75.0), ("color de la paleta", 3723.0), ("sin hora", -1.0),
    ]


def test_a_note_lands_on_the_audio_clock_and_is_shown_on_the_session_clock() -> None:
    notes = [UserNote(note_id="n-1", text="ojo aquí", t=15.0), UserNote("f-1", "suelta", -1.0)]
    text = render(OFFLINE, notes, offset=170.0)
    timeline = text.split("## Your notes")[0]
    assert timeline.index("[0:10] **Them:** Abre") < timeline.index("Note [0:15]")
    assert timeline.index("Note [0:15]") < timeline.index("[0:20] **You:**")
    assert "suelta" not in timeline
    assert "- [no time] suelta" in text


def test_notes_as_the_console_exports_them(tmp_path: Path) -> None:
    # The console's export is "- [m:ss] text"; this used to read as unstamped.
    path = tmp_path / "susurro-notes.md"
    path.write_text("# Susurro notes (2026-12-13 14:48)\n\n- [0:30] revisar el RHI\n"
                    "- [1:02:03] color de la paleta\n")
    notes = notes_from_file(path)
    assert [(n.text, n.t) for n in notes] == [
        ("revisar el RHI", 30.0), ("color de la paleta", 3723.0),
    ]


def test_audio_the_core_recorded_needs_no_matching() -> None:
    recording = Recording(session_id="s", profile_id="p", language="es", mode="business",
                          started_at="now", audio={"t0": 12.5, "t1": 60.0})
    assert recorded_offset(recording) == -12.5


def test_audio_recorded_elsewhere_still_needs_matching() -> None:
    recording = Recording(session_id="s", profile_id="p", language="es", mode="business",
                          started_at="now")
    assert recorded_offset(recording) is None
