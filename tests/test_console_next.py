"""The new console (``web/``, built to ``console-next/``) against a real core.

The core runs on its own thread with fake backends, as in ``test_console.py``;
the page is the compiled bundle, so these tests check what ships. Selectors are
``data-testid``s named after the old console's ids where a control carried over.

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
from core.session.profiles import ProfileStore
from core.stt.fake import ScriptedRecognizer, ScriptedUtterance

ROOT = Path(__file__).resolve().parent.parent
NEXT = ROOT / "console-next"
FIXTURES = Path(__file__).parent / "fixtures" / "profiles"
TOKEN = "test-token"
PROFILE = "en-technical-backend"

SCRIPT = [
    ScriptedUtterance(lane="far", text="Tell me about a hard migration.", frames=4),
    ScriptedUtterance(lane="mic", text="We ran both engines in parallel.", frames=4),
]

pytestmark = pytest.mark.skipif(
    not (NEXT / "index.html").exists(), reason="console-next/ is not built (npm run build)"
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


def _run_core(profiles: Path) -> Iterator[Served]:
    core = Core(
        profiles=ProfileStore(profiles),
        recognizer=ScriptedRecognizer(script=list(SCRIPT), partial_every=2),
        generator=CannedHintGenerator(chunk_delay_s=0.01),
        token=TOKEN,
        context_tokens=16384,
    )
    ready = threading.Event()
    port: list[int] = []
    loop = asyncio.new_event_loop()
    shutdown = asyncio.Event()

    async def main() -> None:
        async with serve_core(core, "127.0.0.1", 0, NEXT) as server:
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
def empty(tmp_path: Path) -> Iterator[Served]:
    directory = tmp_path / "profiles"
    directory.mkdir()
    yield from _run_core(directory)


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

    def test_a_huge_profile_is_flagged_as_too_large(self, page: Page, empty: Served) -> None:
        page.goto(f"{empty.url}/?token={TOKEN}")
        page.locator(tid("new")).click()
        expect(page.locator(tid("editor-label"))).to_be_enabled()
        page.fill(tid("editor-resume"), "x" * 40_000)
        expect(page.locator(tid("size-danger"))).to_be_visible()
