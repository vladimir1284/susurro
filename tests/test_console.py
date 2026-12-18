"""The console (``web/``, built to ``console/``) against a real core.

The core runs on its own thread with fake backends; the page is the compiled
bundle, so these tests check what ships. Selectors are ``data-testid``s.

The reducer itself is covered by Vitest (``web/src/lib/state.test.ts``).
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect, sync_playwright

from core.llm.fake import CannedHintGenerator
from core.server import Core, serve_core
from core.session.audio import wav_header
from core.session.history import HistoryStore, Line, Recording, UserNote
from core.session.profiles import ProfileStore
from core.stt.fake import ScriptedRecognizer, ScriptedUtterance

ROOT = Path(__file__).resolve().parent.parent
CONSOLE = ROOT / "console"
FIXTURES = Path(__file__).parent / "fixtures" / "profiles"
TOKEN = "test-token"
PROFILE = "en-technical-backend"

SCRIPT = [
    ScriptedUtterance(lane="far", text="Tell me about a hard migration.", frames=4),
    ScriptedUtterance(lane="mic", text="We ran both engines in parallel.", frames=4),
]

pytestmark = pytest.mark.skipif(
    not (CONSOLE / "index.html").exists(), reason="console/ is not built (npm run build)"
)


def tid(name: str) -> str:
    return f'[data-testid="{name}"]'


@pytest.fixture(scope="module")
def browser() -> Iterator:
    with sync_playwright() as pw:
        instance = pw.chromium.launch()
        yield instance
        instance.close()


@pytest.fixture
def page(browser) -> Iterator[Page]:
    context = browser.new_context(viewport={"width": 420, "height": 860}, accept_downloads=True)
    page = context.new_page()
    yield page
    context.close()


class Served:
    def __init__(self, url: str, core: Core, loop: asyncio.AbstractEventLoop) -> None:
        self.url, self.core, self.loop = url, core, loop

    def drop_consoles(self) -> None:
        """Close every console socket from the server side, as a Wi-Fi blip does."""

        async def close() -> None:
            for connection in list(self.core.consoles):
                await connection.close()

        asyncio.run_coroutine_threadsafe(close(), self.loop).result(timeout=5)


def _answering_model():
    import httpx

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "test-model"}]})
        return httpx.Response(200, json={"choices": [{"message": {"content": "ready"}}]})

    return httpx.MockTransport(handler)


class UnreachableModel(CannedHintGenerator):
    """A model server that does not answer: the prefill at Start fails."""

    async def prefill(self, preamble, language) -> None:
        raise ConnectionError("connection refused")


def _run_core(
    profiles: Path,
    history: HistoryStore | None = None,
    generator: CannedHintGenerator | None = None,
    **extra,
) -> Iterator[Served]:
    core = Core(
        profiles=ProfileStore(profiles),
        history=history,
        recognizer=ScriptedRecognizer(script=list(SCRIPT), partial_every=2),
        generator=generator or CannedHintGenerator(chunk_delay_s=0.01),
        # Model checks never reach the network: port 8080 may be a real server.
        probe_transport=extra.pop("probe_transport", _answering_model()),
        **extra,
        token=TOKEN,
        context_tokens=16384,
    )
    ready = threading.Event()
    port: list[int] = []
    loop = asyncio.new_event_loop()
    shutdown = asyncio.Event()

    async def main() -> None:
        async with serve_core(core, "127.0.0.1", 0, CONSOLE) as server:
            port.append(server.sockets[0].getsockname()[1])
            ready.set()
            await shutdown.wait()

    def run() -> None:
        asyncio.set_event_loop(loop)
        loop.run_until_complete(main())
        loop.close()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    assert ready.wait(timeout=5), "core did not start"
    yield Served(f"http://127.0.0.1:{port[0]}", core, loop)
    loop.call_soon_threadsafe(shutdown.set)
    thread.join(timeout=5)


@pytest.fixture
def served() -> Iterator[Served]:
    yield from _run_core(FIXTURES)


@pytest.fixture
def writable(tmp_path: Path) -> Iterator[Served]:
    """A core whose profiles directory can be written and emptied."""
    import shutil

    directory = tmp_path / "profiles"
    directory.mkdir()
    for name in ("en-technical-backend.json", "es-business-industrial.json"):
        shutil.copy(FIXTURES / name, directory)
    yield from _run_core(directory)


@pytest.fixture
def recording(tmp_path: Path) -> Iterator[Served]:
    """A core that records every session's transcript."""
    yield from _run_core(FIXTURES, HistoryStore(tmp_path / "sessions", enabled=True))


@pytest.fixture
def no_model(tmp_path: Path) -> Iterator[Served]:
    yield from _run_core(FIXTURES, generator=UnreachableModel(chunk_delay_s=0.01))


@pytest.fixture
def empty(tmp_path: Path) -> Iterator[Served]:
    directory = tmp_path / "profiles"
    directory.mkdir()
    yield from _run_core(directory)


AUDIO_ID = "2026-11-30T13-10-00Z"
PLAIN_ID = "2026-11-29T09-00-00Z"
AUDIO_SECONDS = 12


def _write_wav(path: Path, seconds: int, tone: bool) -> None:
    import math
    import struct

    samples = 16000 * seconds
    data = b"".join(
        struct.pack("<h", int(8000 * math.sin(2 * math.pi * 440 * i / 16000)) if tone else 0)
        for i in range(samples)
    )
    path.write_bytes(wav_header(len(data)) + data)


@pytest.fixture
def sessions(tmp_path: Path) -> Iterator[Served]:
    """A core with two recorded sessions on disk: one with audio, one without."""
    import shutil

    directory = tmp_path / "profiles"
    directory.mkdir()
    shutil.copy(FIXTURES / "en-technical-backend.json", directory)
    store = HistoryStore(tmp_path / "sessions", enabled=False, audio=False, from_console=True)
    lines = [
        Line(lane="far", text="Tell me about the migración.", t=1.0, dur=3.0, seq=1),
        Line(lane="mic", text="We ran both engines.", t=5.0, dur=2.0, seq=1),
        Line(lane="far", text="And the rollback plan?", t=8.0, dur=2.0, seq=2),
    ]
    notes = [UserNote(note_id="n-1", text="ask for the sample file", t=6.0)]
    audio_dir = store.audio_dir(AUDIO_ID)
    audio_dir.mkdir(parents=True)
    _write_wav(audio_dir / "mic.wav", AUDIO_SECONDS, tone=True)
    _write_wav(audio_dir / "far.wav", AUDIO_SECONDS, tone=False)
    store.save(Recording(
        session_id=AUDIO_ID, profile_id=PROFILE, language="en", mode="technical",
        started_at="2026-11-30T13:10:00+00:00", ended_at="2026-11-30T13:10:12+00:00",
        lines=lines, user_notes=notes,
        audio={"lanes": ["mic", "far"], "rate": 16000, "t0": 0.0, "t1": float(AUDIO_SECONDS),
               "bytes": 2 * (44 + 16000 * 2 * AUDIO_SECONDS)},
    ))
    store.save(Recording(
        session_id=PLAIN_ID, profile_id=PROFILE, language="en", mode="technical",
        started_at="2026-11-29T09:00:00+00:00", ended_at="2026-11-29T09:00:05+00:00",
        lines=lines[:1], user_notes=[],
    ))
    yield from _run_core(directory, store)


def open_home(page: Page, served: Served, **params: str) -> None:
    query = "&".join(f"{k}={v}" for k, v in {"token": TOKEN, "profile": PROFILE, **params}.items())
    page.goto(f"{served.url}/?{query}")
    expect(page.locator(tid("start"))).to_be_enabled()


def go_live(page: Page, served: Served, **params: str) -> None:
    open_home(page, served, **params)
    page.locator(tid("start")).click()
    expect(page.locator(tid("session-pill"))).to_contain_text("live")


def capture_far(served: Served):
    """A capture client feeding the far lane: frames of silence, enough for the scripted recognizer."""
    import websockets.sync.client

    from capture.codec import FRAME_BYTES, OpusEncoder
    from core import protocol as p

    class Feed:
        def __enter__(self):
            self.ws = websockets.sync.client.connect(
                f"{served.url.replace('http', 'ws')}/capture?token={TOKEN}"
            )
            self.ws.send(p.Hello(session_id="s", lane="far", client="t/0.1").to_json())
            self.ws.recv()
            return self

        def frames(self, count: int = 4) -> None:
            encoder = OpusEncoder()
            for i in range(count):
                packet = encoder.encode(bytes(FRAME_BYTES))
                self.ws.send(p.AudioFrame(timestamp_us=i * 20_000, payload=packet).encode())

        def __exit__(self, *exc):
            self.ws.close()

    return Feed()


class TestServing:
    def test_the_core_serves_the_bundle(self, page: Page, served: Served) -> None:
        response = page.goto(f"{served.url}/?token={TOKEN}")
        assert response is not None and response.status == 200
        expect(page.locator("h1")).to_have_text("Susurro")

    def test_no_request_leaves_the_machine(self, page: Page, served: Served) -> None:
        # No CDN, webfonts or analytics (design principle 4).
        outside: list[str] = []
        page.on("request", lambda r: outside.append(r.url) if not r.url.startswith(
            (served.url, "ws://127.0.0.1", "data:", "blob:")) else None)
        open_home(page, served)
        assert outside == []


    def test_assets_are_served_with_a_usable_content_type(self, page: Page, served: Served) -> None:
        # A module served as text/plain is refused by the browser, and the
        # failure shows as a blank page rather than an error.
        assets = sorted((CONSOLE / "assets").iterdir())
        assert assets, "the build has no assets"
        for asset in assets:
            response = page.request.get(f"{served.url}/assets/{asset.name}")
            assert response.status == 200
            kind = "javascript" if asset.suffix == ".js" else "css"
            assert kind in response.headers["content-type"], asset.name

    def test_a_path_outside_the_console_directory_is_refused(
        self, page: Page, served: Served
    ) -> None:
        assert page.request.get(f"{served.url}/../pyproject.toml").status == 404
        assert page.request.get(f"{served.url}/%2e%2e/pyproject.toml").status == 404


class TestHome:
    def test_start_needs_a_profile_which_is_never_preselected(
        self, page: Page, served: Served
    ) -> None:
        page.goto(f"{served.url}/?token={TOKEN}")
        expect(page.locator(tid("profile"))).to_have_value("")
        expect(page.locator(tid("start"))).to_be_disabled()
        page.locator(tid("profile")).select_option(PROFILE)
        expect(page.locator(tid("start"))).to_be_enabled()

    def test_start_sends_the_profiles_own_mode(self, page: Page, served: Served) -> None:
        # F1: the console used to send "conversational" whatever the profile said.
        go_live(page, served)
        profile = served.core.profiles.load(PROFILE)
        assert served.core.state.mode == profile.mode

    def test_a_refused_token_says_so(self, page: Page, served: Served) -> None:
        page.goto(f"{served.url}/?token=wrong")
        expect(page.locator(tid("link-pill"))).to_contain_text("token refused")
        expect(page.locator(tid("start"))).to_be_disabled()

    def test_no_token_says_so(self, page: Page, served: Served) -> None:
        page.goto(f"{served.url}/")
        expect(page.locator(tid("link-pill"))).to_contain_text("no token in this link")


class TestLive:
    def test_controls_follow_the_session(self, page: Page, served: Served) -> None:
        open_home(page, served)
        go_live(page, served)
        expect(page.locator(tid("hint-button"))).to_be_enabled()
        page.locator(tid("menu")).click()
        page.locator(tid("menu-stop")).click()
        page.locator(tid("confirm-stop")).click()
        expect(page.locator(tid("session-pill"))).to_have_text("configured")
        expect(page.locator(tid("start"))).to_be_visible()

    def test_stop_asks_first(self, page: Page, served: Served) -> None:
        go_live(page, served)
        page.locator(tid("menu")).click()
        page.locator(tid("menu-stop")).click()
        expect(page.locator(tid("confirm-stop-dialog"))).to_be_visible()
        page.locator(tid("confirm-cancel")).click()
        expect(page.locator(tid("session-pill"))).to_contain_text("live")

    def test_a_hint_streams_in(self, page: Page, served: Served) -> None:
        go_live(page, served)
        page.locator(tid("hint-button")).click()
        expect(page.locator(tid("hint-body"))).to_contain_text("two-pointer")
        expect(page.locator(tid("hint-meta"))).to_contain_text("manual")

    def test_the_hint_chip_sets_the_mode_of_the_button_only(
        self, page: Page, served: Served
    ) -> None:
        go_live(page, served)
        page.locator(tid("hint-style-business")).click()
        page.locator(tid("hint-button")).click()
        expect(page.locator(tid("hint-meta"))).to_contain_text("business")

    def test_space_asks_for_a_hint_on_the_body_but_not_in_a_field(
        self, page: Page, served: Served
    ) -> None:
        go_live(page, served)
        page.locator(tid("note-input")).click()
        page.locator(tid("note-input")).type("two words")
        expect(page.locator(tid("note-input"))).to_have_value("two words")
        assert served.core.state.active_hint is None
        page.locator(tid("note-input")).press("Escape")
        page.locator("body").press("Space")
        expect(page.locator(tid("hint-body"))).to_contain_text("two-pointer")

    def test_the_transcript_fills_from_the_two_lanes(self, page: Page, served: Served) -> None:
        go_live(page, served)
        with capture_far(served) as feed:
            feed.frames()
            expect(page.locator(tid("transcript"))).to_contain_text("hard migration")
            expect(page.locator(tid("transcript"))).to_contain_text("THEM")


class TestStatus:
    """What the status bar says about the parts the user cannot see."""

    def test_a_lane_indicator_follows_its_capture_client(self, page: Page, served: Served) -> None:
        go_live(page, served)
        lane = page.locator(tid("lane-far"))
        expect(lane).to_contain_text("○")
        with capture_far(served):
            expect(lane).to_contain_text("●")
        expect(lane).to_contain_text("○")

    def test_an_unreachable_model_server_is_shown(self, page: Page, no_model: Served) -> None:
        # Without it, pressing Hint does nothing visible and the user presses it again.
        go_live(page, no_model)
        expect(page.locator(tid("model-pill"))).to_contain_text("no model server")

    def test_nothing_is_said_about_a_model_that_answers(self, page: Page, served: Served) -> None:
        go_live(page, served)
        page.locator(tid("hint-button")).click()
        expect(page.locator(tid("hint-body"))).to_contain_text("two-pointer")
        expect(page.locator(tid("model-pill"))).to_have_count(0)

    def test_recording_is_impossible_to_miss_when_it_is_on(
        self, page: Page, recording: Served
    ) -> None:
        go_live(page, recording)
        expect(page.locator(tid("recording-pill"))).to_contain_text("rec")

    def test_no_recording_indicator_when_nothing_is_recorded(self, page: Page, served: Served) -> None:
        go_live(page, served)
        expect(page.locator(tid("recording-pill"))).to_have_count(0)

    def test_the_hint_latency_is_shown_once_measured(self, browser, served: Served) -> None:
        # Only on wide screens: a phone's status bar has no room for it.
        context = browser.new_context(viewport={"width": 1280, "height": 800})
        page = context.new_page()
        try:
            go_live(page, served)
            expect(page.locator(tid("latency-pill"))).to_have_count(0)
            page.locator(tid("hint-button")).click()
            expect(page.locator(tid("hint-body"))).to_contain_text("two-pointer")
            expect(page.locator(tid("latency-pill"))).to_contain_text("ms")
        finally:
            context.close()


class TestNotes:
    def test_a_note_shows_in_the_transcript_and_counts_on_the_tab(
        self, page: Page, served: Served
    ) -> None:
        go_live(page, served)
        expect(page.locator(tid("note-input"))).to_be_enabled()
        page.locator(tid("note-input")).fill("fix the RHI cut")
        page.locator(tid("note-input")).press("Enter")
        expect(page.locator(tid("note-row"))).to_contain_text("fix the RHI cut")
        expect(page.locator(tid("note-row"))).to_contain_text("NOTE 0:")
        expect(page.locator(tid("note-input"))).to_have_value("")
        expect(page.locator(tid("tab-notes"))).to_contain_text("1")
        assert [n.text for n in served.core._user_notes] == ["fix the RHI cut"]

    def test_clicking_a_note_jumps_to_its_row_and_offers_live(
        self, page: Page, served: Served
    ) -> None:
        go_live(page, served)
        page.locator(tid("note-input")).fill("jump here")
        page.locator(tid("note-input")).press("Enter")
        expect(page.locator(tid("note-row"))).to_have_count(1)
        page.locator(tid("tab-notes")).click()
        expect(page.locator(tid("note-item"))).to_contain_text("jump here")
        page.locator(tid("note-item")).click()
        # Back on the transcript, the row marked, and the way back to the live edge shown.
        expect(page.locator(tid("tab-transcript"))).to_have_attribute("aria-selected", "true")
        expect(page.locator(tid("note-row"))).to_have_class(__import__("re").compile("ring-2"))
        expect(page.locator(tid("jump-to-live"))).to_be_visible()
        page.locator(tid("jump-to-live")).click()
        expect(page.locator(tid("jump-to-live"))).to_have_count(0)

    def test_after_stop_the_notes_stay_and_export_in_the_merge_notes_format(
        self, page: Page, served: Served
    ) -> None:
        go_live(page, served)
        page.locator(tid("note-input")).fill("Two failed deploys: ask for the postmortem")
        page.locator(tid("note-input")).press("Enter")
        expect(page.locator(tid("note-row"))).to_have_count(1)
        page.locator(tid("menu")).click()
        page.locator(tid("menu-stop")).click()
        page.locator(tid("confirm-stop")).click()

        card = page.locator(tid("last-session"))
        expect(card).to_be_visible()
        expect(card).to_contain_text("1 note")
        with page.expect_download() as download:
            page.locator(tid("last-export")).click()
        assert download.value.suggested_filename.startswith("susurro-notes-")
        text = Path(download.value.path()).read_text()
        assert text.startswith("# Susurro notes (")
        assert "- [0:" in text and "] Two failed deploys: ask for the postmortem" in text

        # The shipped format is the one bench/merge_notes reads.
        from bench.merge_notes import _STAMP

        line = next(line for line in text.splitlines() if line.startswith("- ["))
        match = _STAMP.match(line)
        assert match and match.group(4) == "Two failed deploys: ask for the postmortem"

    def test_dismiss_clears_them_in_the_core(self, page: Page, served: Served) -> None:
        go_live(page, served)
        page.locator(tid("note-input")).fill("temporary")
        page.locator(tid("note-input")).press("Enter")
        expect(page.locator(tid("note-row"))).to_have_count(1)
        page.locator(tid("menu")).click()
        page.locator(tid("menu-stop")).click()
        page.locator(tid("confirm-stop")).click()
        expect(page.locator(tid("last-session"))).to_be_visible()
        page.locator(tid("last-dismiss")).click()
        expect(page.locator(tid("last-session"))).to_have_count(0)
        assert served.core._user_notes == []

    def test_starting_over_unexported_notes_asks_first(
        self, page: Page, served: Served
    ) -> None:
        go_live(page, served)
        page.locator(tid("note-input")).fill("keep me")
        page.locator(tid("note-input")).press("Enter")
        expect(page.locator(tid("note-row"))).to_have_count(1)
        page.locator(tid("menu")).click()
        page.locator(tid("menu-stop")).click()
        page.locator(tid("confirm-stop")).click()
        expect(page.locator(tid("last-session"))).to_be_visible()
        page.locator(tid("start")).click()
        expect(page.locator(tid("confirm-start-dialog"))).to_contain_text("notes from the last session")
        page.locator(tid("confirm-cancel")).click()
        assert [n.text for n in served.core._user_notes] == ["keep me"]
        page.locator(tid("start")).click()
        page.locator(tid("start-anyway")).click()
        expect(page.locator(tid("session-pill"))).to_contain_text("live")
        assert served.core._user_notes == []


class TestAsk:
    def test_a_question_gets_an_answer_in_the_thread(self, page: Page, served: Served) -> None:
        go_live(page, served)
        page.locator(tid("tab-ask")).click()
        page.locator(tid("ask-input")).fill("How much?")
        page.locator(tid("ask-input")).press("Enter")
        expect(page.locator(tid("ask"))).to_contain_text("How much?")
        expect(page.locator(tid("ask-input"))).to_have_value("")


class TestConnection:
    def test_a_dropped_link_is_reported_and_lines_are_not_duplicated(
        self, page: Page, served: Served
    ) -> None:
        go_live(page, served)
        with capture_far(served) as feed:
            feed.frames()
            expect(page.locator(tid("transcript"))).to_contain_text("hard migration")
            served.drop_consoles()
            # The page reconnects on its own and the core replays the session.
            expect(page.locator(tid("transcript"))).to_contain_text("hard migration", timeout=8000)
            page.wait_for_timeout(500)
            text = page.locator(tid("transcript")).inner_text()
            assert text.count("hard migration") == 1


class TestLostCore:
    def test_a_core_that_goes_away_disables_the_console(self, page: Page, tmp_path: Path) -> None:
        # A console that looks connected while it is not is worse than one that
        # gives up: every control still responds and nothing happens.
        cores = _run_core(FIXTURES)
        served = next(cores)
        open_home(page, served)
        for _ in cores:  # stops the server
            pass
        expect(page.locator(tid("link-pill"))).to_be_visible()
        expect(page.locator(tid("start"))).to_be_disabled()


class TestAudio:
    def test_a_core_without_devices_explains_where_lanes_come_from(
        self, page: Page, served: Served
    ) -> None:
        open_home(page, served)
        page.locator(tid("nav-audio")).click()
        expect(page.locator(tid("audio-empty"))).to_contain_text("susurro-capture")


class TestTheme:
    def test_the_choice_sets_the_theme_and_survives_a_reload(
        self, page: Page, served: Served
    ) -> None:
        open_home(page, served)
        page.locator(tid("theme-light")).click()
        expect(page.locator("html")).to_have_attribute("data-theme", "light")
        page.reload()
        expect(page.locator("html")).to_have_attribute("data-theme", "light")
        page.locator(tid("theme-dark")).click()
        expect(page.locator("html")).to_have_attribute("data-theme", "dark")


class TestDesktop:
    def test_wide_screens_keep_the_transcript_and_the_side_together(
        self, browser, served: Served
    ) -> None:
        context = browser.new_context(viewport={"width": 1280, "height": 800})
        page = context.new_page()
        try:
            go_live(page, served)
            expect(page.locator(tid("transcript"))).to_be_visible()
            expect(page.locator(tid("hint-button"))).to_be_visible()
            expect(page.locator(tid("bleed-up"))).to_be_visible()
            expect(page.locator(tid("hints-auto"))).to_have_text("auto hints: on")
            page.locator(tid("hints-auto")).click()
            expect(page.locator(tid("hints-auto"))).to_have_text("auto hints: off")
            assert served.core.hints_auto is False
            # Notes live in the side panel and the note field under the transcript.
            page.locator(tid("note-input")).fill("wide note")
            page.locator(tid("note-input")).press("Enter")
            expect(page.locator(tid("note-item"))).to_contain_text("wide note")
        finally:
            context.close()


def open_profiles(page: Page, served: Served) -> None:
    page.goto(f"{served.url}/?token={TOKEN}")
    expect(page.locator(tid("profile"))).to_be_enabled()
    page.locator(tid("nav-profiles")).click()


class TestProfileList:
    def test_the_list_shows_each_profile_with_its_size(self, page: Page, writable: Served) -> None:
        open_profiles(page, writable)
        cards = page.locator(tid("profile-card"))
        expect(cards).to_have_count(2)
        # Alphabetical by label, size as an estimate.
        expect(cards.first).to_contain_text("tokens")
        expect(cards.first).to_contain_text("≈")

    def test_delete_takes_two_presses_and_removes_the_file(
        self, page: Page, writable: Served
    ) -> None:
        open_profiles(page, writable)
        victim = "es-business-industrial"
        page.locator(tid(f"profile-delete-{victim}")).click()
        expect(page.locator(tid("profile-delete-warning"))).to_contain_text(f"profiles/{victim}.json")
        assert (writable.core.profiles.directory / f"{victim}.json").exists()
        page.locator(tid(f"profile-delete-{victim}")).click()
        expect(page.locator(tid("profile-card"))).to_have_count(1)
        assert not (writable.core.profiles.directory / f"{victim}.json").exists()

    def test_with_no_profiles_the_first_screen_offers_to_create_one(
        self, page: Page, empty: Served
    ) -> None:
        page.goto(f"{empty.url}/?token={TOKEN}")
        expect(page.locator(tid("first-run"))).to_be_visible()
        expect(page.locator(tid("start"))).to_be_disabled()
        page.locator(tid("first-profile")).click()
        expect(page.locator(tid("editor-label"))).to_be_enabled()


class TestProfileEditor:
    def edit(self, page: Page, served: Served, profile: str = "en-technical-backend") -> None:
        open_profiles(page, served)
        page.locator(tid(f"profile-edit-{profile}")).click()
        expect(page.locator(tid("editor"))).to_have_attribute("data-loaded", "true")

    def test_it_opens_filled_and_save_waits_for_a_change(self, page: Page, writable: Served) -> None:
        self.edit(page, writable)
        expect(page.locator(tid("editor-label"))).to_have_value(
            "Senior backend / platform engineer — English technical screen"
        )
        expect(page.locator(tid("editor-resume"))).not_to_have_value("")
        expect(page.locator(tid("editor-file"))).to_contain_text("profiles/en-technical-backend.json")
        expect(page.locator(tid("editor-save"))).to_be_disabled()
        page.fill(tid("editor-label"), "Renamed from the console")
        expect(page.locator(tid("editor-save"))).to_be_enabled()

    def test_an_edit_is_saved_and_chosen_for_the_next_start(
        self, page: Page, writable: Served
    ) -> None:
        self.edit(page, writable)
        page.fill(tid("editor-label"), "Renamed from the console")
        page.fill(tid("editor-notes"), "remember the cutover story")
        page.locator(tid("editor-save")).click()
        expect(page.locator(tid("editor-status"))).to_have_text("saved")
        saved = writable.core.profiles.load("en-technical-backend")
        assert saved.label == "Renamed from the console"
        assert saved.context["notes"] == "remember the cutover story"
        page.locator(tid("nav-home")).click()
        expect(page.locator(tid("profile"))).to_have_value("en-technical-backend")
        expect(page.locator(f'{tid("profile")} option[value="en-technical-backend"]')).to_contain_text(
            "Renamed from the console"
        )

    def test_the_hint_style_is_saved_and_start_sends_it(self, page: Page, writable: Served) -> None:
        # F1 from the other side: the style chosen in the editor is the session's.
        self.edit(page, writable)
        page.locator(tid("editor-mode-business")).click()
        page.locator(tid("editor-save")).click()
        expect(page.locator(tid("editor-status"))).to_have_text("saved")
        assert writable.core.profiles.load("en-technical-backend").mode == "business"
        page.locator(tid("nav-home")).click()
        page.locator(tid("start")).click()
        expect(page.locator(tid("session-pill"))).to_contain_text("live")
        expect(page.locator(tid("hint-style-business"))).to_have_attribute("aria-pressed", "true")

    def test_the_first_profile_can_be_created_from_nothing(self, page: Page, empty: Served) -> None:
        page.goto(f"{empty.url}/?token={TOKEN}")
        page.locator(tid("first-profile")).click()
        expect(page.locator(tid("editor-label"))).to_be_enabled()
        page.fill(tid("editor-label"), "Reunión de cliente — industrial")
        page.fill(tid("editor-resume"), "Fifteen years of backend work.")
        page.locator(tid("editor-save")).click()
        expect(page.locator(tid("editor-status"))).to_have_text("saved")
        assert empty.core.profiles.list_ids() == ["reunion-de-cliente-industrial"]
        page.locator(tid("nav-home")).click()
        expect(page.locator(tid("profile"))).to_have_value("reunion-de-cliente-industrial")
        expect(page.locator(tid("start"))).to_be_enabled()

    def test_a_profile_needs_a_label_and_some_text(self, page: Page, empty: Served) -> None:
        page.goto(f"{empty.url}/?token={TOKEN}")
        page.locator(tid("new")).click()
        expect(page.locator(tid("editor-label"))).to_be_enabled()
        page.fill(tid("editor-label"), "Only a label")
        expect(page.locator(tid("editor-issues"))).to_contain_text("at least one section")
        expect(page.locator(tid("editor-save"))).to_be_disabled()
        page.fill(tid("editor-resume"), "   ")
        expect(page.locator(tid("editor-save"))).to_be_disabled()
        page.fill(tid("editor-resume"), "now there is text")
        expect(page.locator(tid("editor-save"))).to_be_enabled()

    def test_a_template_sets_the_style_and_prompts_without_filling_text(
        self, page: Page, empty: Served
    ) -> None:
        page.goto(f"{empty.url}/?token={TOKEN}")
        page.locator(tid("new")).click()
        page.locator(tid("template-technical-interview")).click()
        # Prompts are placeholders: nothing is written into the profile.
        expect(page.locator(tid("editor-resume"))).to_have_value("")
        expect(page.locator(tid("editor-resume"))).to_have_attribute("placeholder", __import__("re").compile("CV"))
        expect(page.locator(tid("editor-mode-technical"))).to_have_attribute("aria-checked", "true")
        expect(page.locator(tid("editor-save"))).to_be_disabled()

    def test_duplicate_makes_a_new_file_and_leaves_the_original(
        self, page: Page, writable: Served
    ) -> None:
        open_profiles(page, writable)
        page.locator(tid("profile-duplicate-en-technical-backend")).click()
        expect(page.locator(tid("editor"))).to_have_attribute("data-loaded", "true")
        label = page.locator(tid("editor-label"))
        expect(label).to_have_value(__import__("re").compile(r"\(copy\)$"))
        expect(page.locator(tid("editor-save"))).to_be_enabled()
        original = writable.core.profiles.load("en-technical-backend")
        page.locator(tid("editor-save")).click()
        expect(page.locator(tid("editor-status"))).to_have_text("saved")
        ids = writable.core.profiles.list_ids()
        assert len(ids) == 3 and "en-technical-backend" in ids
        assert writable.core.profiles.load("en-technical-backend") == original

    def test_leaving_with_unsaved_changes_asks_first(self, page: Page, writable: Served) -> None:
        self.edit(page, writable)
        page.fill(tid("editor-label"), "Changed")
        page.locator(tid("editor-close")).click()
        expect(page.locator(tid("confirm-discard-dialog"))).to_be_visible()
        page.locator(tid("confirm-cancel")).click()
        expect(page.locator(tid("editor-label"))).to_have_value("Changed")
        page.locator(tid("editor-close")).click()
        page.locator(tid("confirm-discard")).click()
        expect(page.locator(tid("profile-card")).first).to_be_visible()
        assert writable.core.profiles.load("en-technical-backend").label != "Changed"

    def test_leaving_without_changes_does_not_ask(self, page: Page, writable: Served) -> None:
        self.edit(page, writable)
        page.locator(tid("editor-close")).click()
        expect(page.locator(tid("profile-card")).first).to_be_visible()

    def test_the_preview_is_what_the_core_builds_byte_for_byte(
        self, page: Page, writable: Served
    ) -> None:
        self.edit(page, writable)
        expected = writable.core.profiles.load("en-technical-backend").preamble()
        expect(page.locator(tid("preview-text"))).to_have_text(expected, use_inner_text=False)
        # The preview follows the draft, from the core, after a pause in typing.
        page.fill(tid("editor-notes"), "a brand new standing note")
        expect(page.locator(tid("preview-text"))).to_contain_text("a brand new standing note")
        draft = {k: page.input_value(tid(f"editor-{k}")) for k in ("resume", "role", "notes")}
        from core.session.profiles import Profile

        built = Profile(id="x", label="x", language="en", mode="technical", context=draft).preamble()
        assert page.locator(tid("preview-text")).text_content() == built

    def test_the_size_counts_the_characters_the_core_counts(
        self, page: Page, writable: Served
    ) -> None:
        self.edit(page, writable)
        chars = len(writable.core.profiles.load("en-technical-backend").preamble())
        expect(page.locator(tid("size-meter"))).to_contain_text(f"{chars:,} characters")
        expect(page.locator(tid("size-meter"))).to_contain_text("(estimate)")

    def test_profiles_cannot_be_reached_during_a_call(self, page: Page, writable: Served) -> None:
        # The live profile is loaded in the model, so it must not be edited
        # mid-call (the core refuses too). The live screen is the only one.
        go_live(page, writable)
        page.evaluate("location.hash = '#/profiles/en-technical-backend'")
        expect(page.locator(tid("hint-button"))).to_be_visible()
        expect(page.locator(tid("editor"))).to_have_count(0)

    def test_a_huge_profile_is_flagged_as_too_large(self, page: Page, empty: Served) -> None:
        page.goto(f"{empty.url}/?token={TOKEN}")
        page.locator(tid("new")).click()
        expect(page.locator(tid("editor-label"))).to_be_enabled()
        page.fill(tid("editor-resume"), "x" * 40_000)
        expect(page.locator(tid("size-danger"))).to_be_visible()


class TestHistory:
    def open_list(self, page: Page, served: Served) -> None:
        open_home(page, served)
        page.locator(tid("nav-sessions")).click()
        expect(page.locator(tid("session-row"))).to_have_count(2)

    def open_review(self, page: Page, served: Served, session_id: str = AUDIO_ID) -> None:
        open_home(page, served)
        page.evaluate(f"location.hash = '#/history/{session_id}'")
        expect(page.locator(tid("review-row")).first).to_be_visible()

    def notes_pane(self, page: Page) -> None:
        """On a phone the notes are behind a tab; on desktop they are beside the transcript."""
        tab = page.locator(tid("tab-notes"))
        if tab.is_visible():
            tab.click()

    def test_the_list_shows_each_session_with_its_audio(self, page: Page, sessions: Served) -> None:
        self.open_list(page, sessions)
        rows = page.locator(tid("session-row"))
        # Newest first.
        expect(rows.first).to_have_attribute("data-id", AUDIO_ID)
        expect(rows.first).to_contain_text("3 lines · 1 notes")
        expect(rows.first.locator(tid("session-audio"))).to_contain_text("audio")
        expect(rows.nth(1).locator(tid("session-audio"))).to_have_count(0)
        expect(page.locator(tid("disk"))).to_contain_text("free on that disk")

    def test_the_list_says_why_it_is_empty(self, page: Page, served: Served) -> None:
        open_home(page, served)
        page.locator(tid("nav-sessions")).click()
        expect(page.locator(tid("history-empty"))).to_contain_text("Recording is off")

    def test_delete_takes_two_presses_and_names_what_it_frees(self, page: Page, sessions: Served) -> None:
        self.open_list(page, sessions)
        row = page.locator(f'{tid("session-row")}[data-id="{AUDIO_ID}"]')
        row.locator(tid("session-delete")).click()
        expect(row.locator(tid("session-delete-warning"))).to_contain_text("frees")
        expect(page.locator(tid("session-row"))).to_have_count(2)
        row.locator(tid("session-delete")).click()
        expect(page.locator(tid("session-row"))).to_have_count(1)
        assert not sessions.core.history.audio_dir(AUDIO_ID).exists()

    def test_open_shows_the_transcript_in_time_order_with_notes(self, page: Page, sessions: Served) -> None:
        self.open_list(page, sessions)
        page.locator(f'{tid("session-row")}[data-id="{AUDIO_ID}"] {tid("session-open")}').click()
        rows = page.locator(tid("review-row"))
        expect(rows).to_have_count(4)
        expect(rows.nth(2)).to_contain_text("NOTE")
        expect(rows.nth(2)).to_contain_text("ask for the sample file")
        expect(page.locator(tid("review-title"))).to_contain_text("audio")
        expect(page.locator(tid("player"))).to_be_visible()

    def test_a_session_without_audio_has_no_player_but_a_timeline(self, page: Page, sessions: Served) -> None:
        self.open_review(page, sessions, PLAIN_ID)
        expect(page.locator(tid("player"))).to_have_count(0)
        expect(page.locator(tid("no-audio-note"))).to_be_visible()
        expect(page.locator(tid("timeline"))).to_be_visible()

    def test_the_timeline_is_a_slider_that_moves_with_the_keyboard(self, page: Page, sessions: Served) -> None:
        self.open_review(page, sessions)
        bar = page.locator(tid("timeline"))
        expect(bar).to_have_attribute("role", "slider")
        bar.focus()
        page.keyboard.press("ArrowRight")
        expect(bar).to_have_attribute("aria-valuetext", "0:05 of 0:12")
        page.keyboard.press("ArrowLeft")
        expect(bar).to_have_attribute("aria-valuetext", "0:00 of 0:12")

    def test_clicking_a_line_seeks_the_audio_a_second_early(self, page: Page, sessions: Served) -> None:
        self.open_review(page, sessions)
        page.locator(tid("review-row")).nth(3).click()  # t = 8.0
        expect(page.locator(tid("player-time"))).to_contain_text("0:07")
        position = page.evaluate("document.querySelector('audio').currentTime")
        assert abs(position - 7.0) < 0.2
        # Seeking a second early lands in the previous line, which is the current one.
        expect(page.locator(tid("review-row")).nth(1)).to_have_attribute("aria-current", "true")

    def test_the_audio_plays_and_the_clock_advances(self, page: Page, sessions: Served) -> None:
        self.open_review(page, sessions)
        page.locator(tid("play")).click()
        page.wait_for_function("document.querySelector('audio').currentTime > 0.5", timeout=8000)
        expect(page.locator(tid("play"))).to_have_attribute("aria-label", "Pause")
        page.locator(tid("play")).click()
        expect(page.locator(tid("play"))).to_have_attribute("aria-label", "Play")

    def test_the_server_serves_the_audio_by_range_with_the_token(self, page: Page, sessions: Served) -> None:
        self.open_review(page, sessions)
        src = page.evaluate("document.querySelector('audio').getAttribute('src')")
        assert f"token={TOKEN}" in src
        status = page.evaluate(
            "src => fetch(src, {headers: {Range: 'bytes=0-43'}}).then(r => r.status)", src
        )
        assert status == 206

    def test_speed_is_applied_to_the_element(self, page: Page, sessions: Served) -> None:
        self.open_review(page, sessions)
        page.locator(tid("speed")).select_option("1.5")
        assert page.evaluate("document.querySelector('audio').playbackRate") == 1.5

    def test_search_ignores_accents_and_marks_the_timeline(self, page: Page, sessions: Served) -> None:
        self.open_review(page, sessions)
        page.locator(tid("search")).fill("MIGRACION")
        expect(page.locator(tid("hit-count"))).to_contain_text("0 / 1")
        expect(page.locator(tid("mark-hit"))).to_have_count(1)
        page.locator(tid("search")).press("Enter")
        expect(page.locator(tid("hit-count"))).to_contain_text("1 / 1")

    def test_filters_add_and_remove_rows(self, page: Page, sessions: Served) -> None:
        self.open_review(page, sessions)
        page.locator(tid("f-you")).click()
        expect(page.locator(tid("review-row"))).to_have_count(3)
        page.locator(tid("f-notes")).click()
        expect(page.locator(tid("review-row"))).to_have_count(2)

    def test_a_note_jumps_the_transcript_and_audio(self, page: Page, sessions: Served) -> None:
        self.open_review(page, sessions)
        self.notes_pane(page)
        page.locator(tid("review-note")).click()  # t = 6.0
        expect(page.locator(tid("player-time"))).to_contain_text("0:05")

    def test_export_downloads_the_markdown(self, page: Page, sessions: Served) -> None:
        self.open_review(page, sessions)
        self.notes_pane(page)
        with page.expect_download() as info:
            page.locator(tid("export-md")).click()
        assert info.value.suggested_filename == f"susurro-{AUDIO_ID}.md"
        text = Path(info.value.path()).read_text()
        assert text.startswith("# Session ")

    def test_exported_notes_use_the_stamp_format_the_merge_tool_reads(
        self, page: Page, sessions: Served
    ) -> None:
        self.open_review(page, sessions)
        self.notes_pane(page)
        with page.expect_download() as info:
            page.locator(tid("export-notes")).click()
        assert "- [0:06] ask for the sample file" in Path(info.value.path()).read_text()

    def test_deleting_only_the_audio_keeps_the_transcript(self, page: Page, sessions: Served) -> None:
        self.open_review(page, sessions)
        self.notes_pane(page)
        page.locator(tid("delete-audio")).click()
        expect(page.locator(tid("delete-audio-warning"))).to_contain_text("transcript stays")
        page.locator(tid("delete-audio")).click()
        expect(page.locator(tid("player"))).to_have_count(0)
        expect(page.locator(tid("review-row"))).to_have_count(4)
        assert not sessions.core.history.audio_dir(AUDIO_ID).exists()
        assert sessions.core.history.load(AUDIO_ID).lines

    def test_an_unknown_session_says_so(self, page: Page, sessions: Served) -> None:
        open_home(page, sessions)
        page.evaluate("location.hash = '#/history/2020-01-01T00-00-00Z'")
        expect(page.locator(tid("review-loading"))).to_contain_text("could not be opened")

    def test_space_plays_only_outside_inputs(self, page: Page, sessions: Served) -> None:
        self.open_review(page, sessions)
        page.locator(tid("search")).click()
        page.keyboard.press("Space")
        expect(page.locator(tid("play"))).to_have_attribute("aria-label", "Play")
        page.locator("main").click(position={"x": 2, "y": 2})
        page.keyboard.press("Space")
        expect(page.locator(tid("play"))).to_have_attribute("aria-label", "Pause")


class TestModels:
    def open_models(self, page: Page, served: Served) -> None:
        open_home(page, served)
        page.locator(tid("nav-models")).click()
        expect(page.locator(tid("slot-llm"))).to_be_visible()

    def connect_hints(self, page: Page, url: str | None = None) -> None:
        page.locator(tid("slot-edit-llm")).click()
        page.locator(tid("kind-llm-openai")).check()
        if url:
            page.fill(tid("url-llm"), url)

    def test_three_slots_say_what_they_are(self, page: Page, served: Served) -> None:
        self.open_models(page, served)
        for slot in ("stt", "llm", "assistant"):
            expect(page.locator(tid(f"slot-{slot}"))).to_be_visible()
        # The test core runs fakes: nothing real is connected.
        expect(page.locator(tid("slot-status-llm"))).to_have_attribute("data-status", "not-configured")
        expect(page.locator(tid("slot-edit-llm"))).to_have_text("Connect")
        expect(page.locator(tid("slot-what-assistant"))).to_have_text("the hint model")

    def test_connect_test_and_save_a_hint_server(self, page: Page, served: Served) -> None:
        from core.llm.openai_compat import OpenAICompatGenerator

        self.open_models(page, served)
        self.connect_hints(page)
        page.locator(tid("fill-llm-ollama")).click()
        expect(page.locator(tid("url-llm"))).to_have_value("http://127.0.0.1:11434")
        page.fill(tid("model-llm"), "qwen3.5:9b")
        page.locator(tid("slot-test-llm")).click()
        expect(page.locator(tid("slot-test-result-llm"))).to_contain_text("Answered")
        page.locator(tid("slot-save-llm")).click()
        expect(page.locator(tid("slot-editor-llm"))).to_have_count(0)
        expect(page.locator(tid("slot-what-llm"))).to_have_text("qwen3.5:9b · 127.0.0.1:11434")
        expect(page.locator(tid("slot-llm"))).to_contain_text("from the console")
        assert isinstance(served.core.generator, OpenAICompatGenerator)
        assert served.core.generator.base_url == "http://127.0.0.1:11434"

    def test_saving_what_is_already_there_still_closes(self, page: Page, served: Served) -> None:
        self.open_models(page, served)
        page.locator(tid("slot-edit-llm")).click()
        expect(page.locator(tid("kind-llm-fake"))).to_be_checked()
        page.locator(tid("slot-save-llm")).click()
        expect(page.locator(tid("slot-editor-llm"))).to_have_count(0)

    def test_saving_another_slot_does_not_invent_a_context(
        self, page: Page, served: Served
    ) -> None:
        # The test core's configuration declares no context: no profile budget.
        self.open_models(page, served)
        page.locator(tid("slot-edit-stt")).click()
        page.locator(tid("slot-save-stt")).click()
        expect(page.locator(tid("slot-editor-stt"))).to_have_count(0)
        assert "context_tokens" not in served.core.models.overlay["llm"]
        assert served.core.context_tokens == 0
        self.connect_hints(page)
        expect(page.locator(tid("context-llm"))).to_have_value("")
        expect(page.locator(tid("context-undeclared-llm"))).to_be_visible()

    def test_an_address_the_core_would_refuse_is_said_before_sending(
        self, page: Page, served: Served
    ) -> None:
        self.open_models(page, served)
        self.connect_hints(page, "http://127.0.0.1:8080/v1")
        expect(page.locator(tid("slot-issues-llm"))).to_contain_text("no path")
        expect(page.locator(tid("slot-save-llm"))).to_be_disabled()

    def test_a_remote_server_asks_first_and_then_stays_flagged(
        self, page: Page, served: Served
    ) -> None:
        self.open_models(page, served)
        self.connect_hints(page, "http://8.8.8.8:8080")
        page.locator(tid("slot-save-llm")).click()
        expect(page.locator(tid("confirm-remote-dialog-llm"))).to_contain_text("8.8.8.8:8080")
        assert served.core.generator.__class__.__name__ == "CannedHintGenerator"
        page.locator(tid("confirm-remote")).click()
        expect(page.locator(tid("remote-pill"))).to_contain_text("remote model: 8.8.8.8:8080")
        expect(page.locator(tid("slot-remote-llm"))).to_be_visible()

    def test_replace_with_nothing_typed_keeps_the_key(self, page: Page, served: Served) -> None:
        self.open_models(page, served)
        self.connect_hints(page)
        page.fill(tid("key-llm"), "sk-secret")
        page.locator(tid("slot-save-llm")).click()
        expect(page.locator(tid("slot-editor-llm"))).to_have_count(0)
        assert served.core.generator.api_key == "sk-secret"
        page.locator(tid("slot-edit-llm")).click()
        page.locator(tid("advanced-llm")).click()
        page.locator(tid("key-replace-llm")).click()
        page.fill(tid("model-llm"), "other")
        page.locator(tid("slot-save-llm")).click()
        expect(page.locator(tid("slot-editor-llm"))).to_have_count(0)
        # Only Remove deletes a key: an empty Replace field is not a new key.
        assert served.core.generator.api_key == "sk-secret"

    def test_the_remote_question_names_every_remote_server(
        self, page: Page, served: Served
    ) -> None:
        self.open_models(page, served)
        self.connect_hints(page, "http://8.8.8.8:8080")
        page.locator(tid("slot-save-llm")).click()
        page.locator(tid("confirm-remote")).click()
        expect(page.locator(tid("slot-remote-llm"))).to_be_visible()
        # A local questions model: the hint server is still remote, and the
        # confirmation covers it too, so the question has to name it.
        page.locator(tid("slot-edit-assistant")).click()
        page.locator(tid("assistant-same")).uncheck()
        page.locator(tid("kind-assistant-openai")).check()
        page.fill(tid("url-assistant"), "http://127.0.0.1:8082")
        page.locator(tid("slot-save-assistant")).click()
        expect(page.locator(tid("confirm-remote-dialog-assistant"))).to_contain_text("llm at http://8.8.8.8:8080")

    def test_a_failing_test_says_what_to_fix(self, page: Page, tmp_path: Path) -> None:
        import httpx

        def thinking(request: httpx.Request) -> httpx.Response:
            message = {"content": "", "reasoning_content": "Let me think"}
            return httpx.Response(200, json={"choices": [{"message": message}]})

        for served in _run_core(FIXTURES, probe_transport=httpx.MockTransport(thinking)):
            self.open_models(page, served)
            self.connect_hints(page)
            page.locator(tid("slot-test-llm")).click()
            expect(page.locator(tid("slot-test-result-llm"))).to_contain_text("--reasoning off")

    def test_saved_models_outlive_the_page_and_reset_goes_back_to_the_file(
        self, page: Page, tmp_path: Path
    ) -> None:
        from core.models_config import ModelSettings

        settings = ModelSettings.load({}, tmp_path / "models.json")
        for served in _run_core(FIXTURES, models=settings):
            self.open_models(page, served)
            expect(page.locator(tid("models-reset"))).to_have_count(0)
            self.connect_hints(page)
            page.locator(tid("slot-save-llm")).click()
            expect(page.locator(tid("models-overlay"))).to_contain_text("Saved from the console")
            assert (tmp_path / "models.json").exists()
            page.reload()
            expect(page.locator(tid("slot-what-llm"))).to_contain_text("127.0.0.1:8080")
            page.locator(tid("models-reset")).click()
            page.locator(tid("confirm-reset")).click()
            expect(page.locator(tid("slot-status-llm"))).to_have_attribute("data-status", "not-configured")
            assert not (tmp_path / "models.json").exists()

    def test_the_questions_model_is_the_hint_model_unless_separated(
        self, page: Page, served: Served
    ) -> None:
        self.open_models(page, served)
        page.locator(tid("slot-edit-assistant")).click()
        expect(page.locator(tid("assistant-same"))).to_be_checked()
        expect(page.locator(tid("slot-test-assistant"))).to_have_count(0)
        page.locator(tid("assistant-same")).uncheck()
        page.locator(tid("kind-assistant-openai")).check()
        page.fill(tid("url-assistant"), "http://192.168.1.20:8082")
        page.locator(tid("slot-save-assistant")).click()
        expect(page.locator(tid("slot-what-assistant"))).to_contain_text("192.168.1.20:8082")
        assert served.core.assistant is not None

    def test_read_only_when_the_core_says_so(self, page: Page, served: Served) -> None:
        served.core.models_editable = False
        self.open_models(page, served)
        expect(page.locator(tid("models-readonly"))).to_be_visible()
        expect(page.locator(tid("slot-edit-llm"))).to_be_disabled()

    def test_the_equivalent_toml_is_shown(self, page: Page, served: Served) -> None:
        self.open_models(page, served)
        page.locator(tid("models-toml")).locator("summary").click()
        expect(page.locator(tid("models-toml-text"))).to_contain_text("[llm]")
        expect(page.locator(tid("models-toml-text"))).to_contain_text("no [assistant]")

    def test_home_tests_every_model(self, page: Page, served: Served) -> None:
        open_home(page, served)
        expect(page.locator(tid("ready-assistant"))).to_contain_text("Questions")
        page.locator(tid("ready-test")).click()
        # Fakes: a demo backend is "not configured", whatever the test says.
        expect(page.locator(tid("ready-llm"))).to_contain_text("Not configured")
        expect(page.locator(tid("ready-test"))).to_be_enabled()
