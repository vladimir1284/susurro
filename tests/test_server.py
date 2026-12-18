"""Server integration tests, over real WebSocket connections.

The backends are fakes, so these run anywhere — including on hardware that
cannot host a model at all. What is being tested is the plumbing: routing,
authorization, lane registration, the session state machine as the server
drives it, and the hint lifecycle.

One assertion here matters more than the rest:
``generator.prefill_count == 1`` after several hints. The entire latency
argument in docs/architecture/inference.md rests on the preamble being
processed once per session rather than once per hint, and that is a property of
this server, not of any model.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
import websockets

from capture.codec import FRAME_SAMPLES, OpusEncoder
from core import protocol as p
from core.llm.fake import CannedHintGenerator
from core.server import Core, serve_core
from core.session.history import HistoryStore, Line
from core.session.memory import ConversationMemory
from core.session.profiles import ProfileStore
from core.stt.base import Segment
from core.stt.fake import ScriptedRecognizer, ScriptedUtterance
from core.stt.whisper import WhisperRecognizer

FIXTURES = Path(__file__).parent / "fixtures" / "profiles"
TOKEN = "test-token"

def opus_frame(encoder: OpusEncoder, n: int) -> bytes:
    """A real Opus packet. The server decodes before recognizing, so a frame of
    arbitrary bytes would be testing the decoder's tolerance rather than the
    path under test."""
    pcm = b"".join(
        int(3000 * ((i + n) % 32 - 16) / 16).to_bytes(2, "little", signed=True)
        for i in range(FRAME_SAMPLES)
    )
    return p.AudioFrame(timestamp_us=n * 20_000, payload=encoder.encode(pcm)).encode()


SCRIPT = [
    ScriptedUtterance(lane="far", text="So tell me about a hard migration.", frames=4),
    ScriptedUtterance(lane="mic", text="We ran both engines in parallel.", frames=4),
]


@pytest.fixture
async def core() -> Core:
    return Core(
        profiles=ProfileStore(FIXTURES),
        recognizer=ScriptedRecognizer(script=list(SCRIPT), partial_every=2),
        generator=CannedHintGenerator(),
        token=TOKEN,
    )


@pytest.fixture
async def url(core: Core) -> AsyncIterator[str]:
    # The server's own routing, not a copy of it: three test modules used to
    # reimplement this, so the real one was never executed by anything.
    async with serve_core(core, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        yield f"ws://127.0.0.1:{port}"


async def recv_json(ws: websockets.ClientConnection) -> dict:
    return json.loads(await ws.recv())


async def drain(ws: websockets.ClientConnection, kind: str, limit: int = 40) -> dict:
    """Read console events until one of ``kind`` arrives."""
    for _ in range(limit):
        event = await recv_json(ws)
        if event["type"] == kind:
            return event
    raise AssertionError(f"no {kind!r} event in {limit} messages")


async def await_phase(
    ws: websockets.ClientConnection, phase: str, limit: int = 40
) -> dict:
    """Wait for a specific session phase.

    More than one `state` arrives around session.start: the core announces
    that the speech model is loading before it announces that the session is
    live, so that a first run -- which downloads the model -- does not look
    like a hang.
    """
    for _ in range(limit):
        event = await recv_json(ws)
        if event["type"] == "state" and event["session"] == phase:
            return event
    raise AssertionError(f"session never reached {phase!r} in {limit} messages")


async def open_console(url: str) -> websockets.ClientConnection:
    ws = await websockets.connect(f"{url}/console?token={TOKEN}")
    # A console is greeted with the profiles it can choose from, then the
    # session state.
    await drain(ws, "state")
    return ws


async def go_live(console: websockets.ClientConnection, profile: str, language: str,
                  mode: str) -> None:
    await console.send(
        json.dumps(
            {
                "type": "session.config",
                "profile_id": profile,
                "language": language,
                "mode": mode,
            }
        )
    )
    await drain(console, "state")
    await console.send(json.dumps({"type": "session.start"}))
    await await_phase(console, "live")


class TestAuthorization:
    @pytest.mark.parametrize("endpoint", ["console", "capture"])
    async def test_a_wrong_token_is_refused(self, url: str, endpoint: str) -> None:
        async with websockets.connect(f"{url}/{endpoint}?token=wrong") as ws:
            with pytest.raises(websockets.exceptions.ConnectionClosed):
                await ws.recv()
            assert ws.close_code == 1008

    @pytest.mark.parametrize("endpoint", ["console", "capture"])
    async def test_a_missing_token_is_refused(self, url: str, endpoint: str) -> None:
        async with websockets.connect(f"{url}/{endpoint}") as ws:
            with pytest.raises(websockets.exceptions.ConnectionClosed):
                await ws.recv()
            assert ws.close_code == 1008

    async def test_a_refused_token_is_logged_once_not_per_retry(
        self, url: str, caplog: pytest.LogCaptureFixture
    ) -> None:
        # A console opened without the token retries every second. The core
        # closed each attempt without a word, so the only sign was a console
        # stuck on "reconnecting"; one line per retry would bury the log instead.
        caplog.set_level("WARNING", logger="susurro.core")
        for _ in range(3):
            async with websockets.connect(f"{url}/console") as ws:
                with pytest.raises(websockets.exceptions.ConnectionClosed):
                    await ws.recv()
        refused = [r for r in caplog.records if "token" in r.getMessage()]
        assert len(refused) == 1
        assert "/console" in refused[0].getMessage()
        assert "missing" in refused[0].getMessage()

    async def test_an_unknown_endpoint_is_refused(self, url: str) -> None:
        async with websockets.connect(f"{url}/nope?token={TOKEN}") as ws:
            with pytest.raises(websockets.exceptions.ConnectionClosed):
                await ws.recv()
            assert ws.close_code == 1003


class TestConsoleSession:
    async def test_a_console_gets_state_on_connect(self, url: str) -> None:
        async with websockets.connect(f"{url}/console?token={TOKEN}") as ws:
            assert (await recv_json(ws))["type"] == "profiles"
            assert (await recv_json(ws))["type"] == "models"
            event = await recv_json(ws)
            assert event["type"] == "state"
            assert event["session"] == "idle"
            assert event["lanes"] == {"mic": "down", "far": "down"}

    async def test_start_before_config_is_refused(self, url: str) -> None:
        console = await open_console(url)
        await console.send(json.dumps({"type": "session.start"}))
        error = await recv_json(console)
        assert error["type"] == "error"
        assert error["code"] == "bad_transition"
        await console.close()

    async def test_a_profile_language_mismatch_is_refused(self, url: str) -> None:
        # The profile decides which recognizer is loaded. A session.config that
        # disagrees with it is a bug in the console, not a preference.
        console = await open_console(url)
        await console.send(
            json.dumps(
                {
                    "type": "session.config",
                    "profile_id": "es-business-industrial",
                    "language": "en",
                    "mode": "business",
                }
            )
        )
        error = await recv_json(console)
        assert error["type"] == "error"
        assert "es-business-industrial" in error["detail"]
        await console.close()

    async def test_an_unknown_profile_is_refused(self, url: str) -> None:
        console = await open_console(url)
        await console.send(
            json.dumps(
                {
                    "type": "session.config",
                    "profile_id": "absent",
                    "language": "en",
                    "mode": "technical",
                }
            )
        )
        assert (await recv_json(console))["code"] == "bad_request"
        await console.close()

    async def test_config_is_refused_while_live(self, url: str) -> None:
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "technical")
        await console.send(
            json.dumps(
                {
                    "type": "session.config",
                    "profile_id": "es-business-industrial",
                    "language": "es",
                    "mode": "business",
                }
            )
        )
        assert (await recv_json(console))["code"] == "bad_transition"
        await console.close()

    async def test_a_malformed_command_is_reported_not_fatal(self, url: str) -> None:
        console = await open_console(url)
        await console.send('{"type":"session.pause"}')
        assert (await recv_json(console))["code"] == "malformed_message"
        # The connection survives: one bad message must not drop the console
        # in the middle of a call.
        await console.send(json.dumps({"type": "session.stop"}))
        assert (await recv_json(console))["type"] == "error"
        await console.close()


class TestCapture:
    async def test_hello_is_acknowledged_and_lane_goes_up(
        self, url: str, core: Core
    ) -> None:
        console = await open_console(url)
        async with websockets.connect(f"{url}/capture?token={TOKEN}") as capture:
            await capture.send(
                p.Hello(session_id="s", lane="far", client="test/0.1").to_json()
            )
            assert (await recv_json(capture))["type"] == "ready"
            assert (await drain(console, "state"))["lanes"]["far"] == "up"
        assert (await drain(console, "state"))["lanes"]["far"] == "down"
        await console.close()

    async def test_a_lane_cannot_be_claimed_twice(self, url: str) -> None:
        async with websockets.connect(f"{url}/capture?token={TOKEN}") as first:
            await first.send(
                p.Hello(session_id="s", lane="mic", client="test/0.1").to_json()
            )
            await recv_json(first)
            async with websockets.connect(f"{url}/capture?token={TOKEN}") as second:
                await second.send(
                    p.Hello(session_id="s", lane="mic", client="other/0.1").to_json()
                )
                error = await recv_json(second)
                assert error["code"] == "lane_busy"

    async def test_an_unsupported_version_is_reported_before_closing(
        self, url: str
    ) -> None:
        async with websockets.connect(f"{url}/capture?token={TOKEN}") as capture:
            await capture.send(
                json.dumps(
                    {
                        "type": "hello",
                        "protocol": 99,
                        "session_id": "s",
                        "lane": "mic",
                        "codec": "opus",
                        "sample_rate": 16000,
                        "frame_ms": 20,
                        "client": "test/0.1",
                    }
                )
            )
            assert (await recv_json(capture))["code"] == "unsupported_version"

    async def test_text_on_the_capture_socket_is_rejected(self, url: str) -> None:
        async with websockets.connect(f"{url}/capture?token={TOKEN}") as capture:
            await capture.send(
                p.Hello(session_id="s", lane="mic", client="test/0.1").to_json()
            )
            await recv_json(capture)
            await capture.send("this should have been binary")
            assert (await recv_json(capture))["code"] == "malformed_frame"

    async def test_a_malformed_frame_is_reported_not_fatal(self, url: str) -> None:
        async with websockets.connect(f"{url}/capture?token={TOKEN}") as capture:
            await capture.send(
                p.Hello(session_id="s", lane="mic", client="test/0.1").to_json()
            )
            await recv_json(capture)
            await capture.send(b"\x00" * 4)  # shorter than a timestamp
            assert (await recv_json(capture))["code"] == "malformed_frame"
            await capture.send(opus_frame(OpusEncoder(), 1))

    async def test_frames_before_session_start_are_dropped(
        self, url: str, core: Core
    ) -> None:
        async with websockets.connect(f"{url}/capture?token={TOKEN}") as capture:
            await capture.send(
                p.Hello(session_id="s", lane="far", client="test/0.1").to_json()
            )
            await recv_json(capture)
            encoder = OpusEncoder()
            for i in range(10):
                await capture.send(opus_frame(encoder, i))
        assert core.transcript == []


class TestTranscriptFlow:
    async def test_partials_then_a_final_reach_the_console(
        self, url: str, core: Core
    ) -> None:
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "technical")
        async with websockets.connect(f"{url}/capture?token={TOKEN}") as capture:
            await capture.send(
                p.Hello(session_id="s", lane="far", client="test/0.1").to_json()
            )
            await recv_json(capture)
            await drain(console, "state")
            encoder = OpusEncoder()
            for i in range(4):
                await capture.send(opus_frame(encoder, i))
            partial = await drain(console, "transcript.partial")
            final = await drain(console, "transcript.final")

        assert partial["lane"] == "far"
        assert final["text"] == "So tell me about a hard migration."
        assert final["seq"] == 1
        # Only the final is kept for the model, and it is attributed by lane
        # rather than by any speaker model.
        assert core.transcript == ["them: So tell me about a hard migration."]
        await console.close()


class TestHints:
    async def test_a_hint_streams_and_completes(self, url: str, core: Core) -> None:
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        await console.send(
            json.dumps({"type": "hint.request", "mode": "conversational"})
        )
        start = await drain(console, "hint.start")
        assert start["trigger"] == "manual"
        delta = await drain(console, "hint.delta")
        assert delta["hint_id"] == start["hint_id"]
        end = await drain(console, "hint.end")
        assert end["reason"] == "complete"
        assert end["tokens"] >= 1
        await console.close()

    async def test_the_preamble_is_prefilled_once_per_session_not_per_hint(
        self, url: str, core: Core
    ) -> None:
        # This is the assertion the latency budget depends on.
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        for _ in range(3):
            await console.send(
                json.dumps({"type": "hint.request", "mode": "conversational"})
            )
            await drain(console, "hint.end")
        assert core.generator.prefill_count == 1
        assert core.generator.prefilled.startswith("## BACKGROUND")
        assert core.generator.prefilled_language == "en"
        await console.close()

    async def test_a_hint_sees_the_committed_transcript(
        self, url: str, core: Core
    ) -> None:
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        core.transcript.append("them: what did you do?")
        await console.send(
            json.dumps({"type": "hint.request", "mode": "conversational"})
        )
        await drain(console, "hint.end")
        assert core.generator.contexts[-1].transcript == ("them: what did you do?",)
        await console.close()

    async def test_a_hint_requires_a_live_session(self, url: str) -> None:
        console = await open_console(url)
        await console.send(
            json.dumps({"type": "hint.request", "mode": "conversational"})
        )
        assert (await recv_json(console))["code"] == "bad_transition"
        await console.close()

    async def test_a_slow_hint_can_be_cancelled(self, url: str, core: Core) -> None:
        core.generator.chunk_delay_s = 0.05
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        await console.send(
            json.dumps({"type": "hint.request", "mode": "conversational"})
        )
        start = await drain(console, "hint.start")
        await console.send(
            json.dumps({"type": "hint.cancel", "hint_id": start["hint_id"]})
        )
        end = await drain(console, "hint.end")
        assert end["reason"] == "cancelled"
        assert end["hint_id"] == start["hint_id"]
        await console.close()

    async def test_a_new_request_supersedes_one_in_flight(
        self, url: str, core: Core
    ) -> None:
        # A speculative hint is often still streaming when the next end-of-turn
        # arrives. The newer question is the one worth answering.
        core.generator.chunk_delay_s = 0.05
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        await console.send(
            json.dumps({"type": "hint.request", "mode": "conversational"})
        )
        first = await drain(console, "hint.start")
        await console.send(
            json.dumps({"type": "hint.request", "mode": "conversational"})
        )
        cancelled = await drain(console, "hint.end")
        assert cancelled["hint_id"] == first["hint_id"]
        assert cancelled["reason"] == "cancelled"
        second = await drain(console, "hint.start")
        assert second["hint_id"] != first["hint_id"]
        await console.close()

    async def test_stopping_a_session_clears_the_transcript(
        self, url: str, core: Core
    ) -> None:
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        core.transcript.append("them: something")
        await console.send(json.dumps({"type": "session.stop"}))
        await await_phase(console, "configured")
        assert core.transcript == []
        await console.close()


class TestHintCancellationIsReliable:
    """D2 and D3 of AUDIT.md: a cancel that silently did nothing."""

    async def test_stopping_the_session_ends_the_hint_in_flight(
        self, url: str, core: Core, tmp_path: Path
    ) -> None:
        core.history = HistoryStore(tmp_path, enabled=True)
        core.generator.chunk_delay_s = 0.05
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        await console.send(
            json.dumps({"type": "hint.request", "mode": "conversational"})
        )
        await drain(console, "hint.delta")
        await console.send(json.dumps({"type": "session.stop"}))

        # Collect everything that arrives from the stop onwards, including
        # whatever precedes the state change.
        await asyncio.sleep(0.4)
        events = []
        while True:
            try:
                events.append(json.loads(await asyncio.wait_for(console.recv(), 0.1)))
            except TimeoutError:
                break
        types = [e["type"] for e in events]
        ends = [i for i, t in enumerate(types) if t == "hint.end"]
        assert len(ends) == 1
        assert ends and events[ends[0]]["reason"] == "cancelled"
        assert "hint.delta" not in types[ends[0] + 1 :]
        assert core._hint_task is None
        # The model is not left busy and the partial text is recorded.
        recorded = core.history.load(core.history.list_sessions()[0]["session_id"])
        assert recorded.hints[0].reason == "cancelled"
        assert recorded.hints[0].text
        await console.close()

    async def test_stop_sends_exactly_one_cancelled_end(
        self, url: str, core: Core
    ) -> None:
        core.generator.chunk_delay_s = 0.05
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        await console.send(
            json.dumps({"type": "hint.request", "mode": "conversational"})
        )
        await drain(console, "hint.delta")
        await console.send(json.dumps({"type": "session.stop"}))
        end = await drain(console, "hint.end")
        assert end["reason"] == "cancelled"
        await await_phase(console, "configured")
        await asyncio.sleep(0.3)
        assert core._hint_task is None
        await console.close()

    async def test_a_stale_cancel_does_not_make_the_live_hint_uncancellable(
        self, url: str, core: Core
    ) -> None:
        core.generator.chunk_delay_s = 0.05
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        await console.send(
            json.dumps({"type": "hint.request", "mode": "conversational"})
        )
        start = await drain(console, "hint.start")
        await console.send(json.dumps({"type": "hint.cancel", "hint_id": "h-999"}))
        await console.send(
            json.dumps({"type": "hint.cancel", "hint_id": start["hint_id"]})
        )
        end = await drain(console, "hint.end")
        assert end["reason"] == "cancelled"
        assert end["hint_id"] == start["hint_id"]
        await console.close()


class TestProfileListing:
    async def test_a_console_is_greeted_with_the_profiles(self, url: str) -> None:
        async with websockets.connect(f"{url}/console?token={TOKEN}") as ws:
            event = await recv_json(ws)
            assert event["type"] == "profiles"
            assert {entry["id"] for entry in event["profiles"]} == {
                "en-technical-backend",
                "es-business-industrial",
            }

    async def test_the_listing_carries_what_the_picker_renders(self, url: str) -> None:
        async with websockets.connect(f"{url}/console?token={TOKEN}") as ws:
            entry = (await recv_json(ws))["profiles"][0]
            assert set(entry) == {"id", "label", "language", "mode", "chars"}

    async def test_it_can_be_asked_for_again(self, url: str) -> None:
        console = await open_console(url)
        await console.send(json.dumps({"type": "profiles.request"}))
        assert (await recv_json(console))["type"] == "profiles"
        await console.close()

    async def test_an_unreadable_profile_does_not_hide_the_rest(
        self, tmp_path: Path, core: Core
    ) -> None:
        # One bad file in the directory must not leave the console with an
        # empty picker and no way to start anything.
        import shutil

        shutil.copy(FIXTURES / "en-technical-backend.json", tmp_path)
        (tmp_path / "broken.json").write_text("{not json")
        core.profiles = ProfileStore(tmp_path)
        listing = json.loads(core.profiles_event())
        assert [entry["id"] for entry in listing["profiles"]] == [
            "en-technical-backend"
        ]


class TestProfileEditing:
    @pytest.fixture
    def writable(self, tmp_path: Path, core: Core) -> Path:
        import shutil

        shutil.copy(FIXTURES / "en-technical-backend.json", tmp_path)
        core.profiles = ProfileStore(tmp_path)
        return tmp_path

    async def test_a_profile_can_be_fetched_in_full(self, url: str) -> None:
        console = await open_console(url)
        await console.send(
            json.dumps(
                {"type": "profile.request", "profile_id": "en-technical-backend"}
            )
        )
        event = await recv_json(console)
        assert event["type"] == "profile"
        # The listing carries labels only; the editor needs the context.
        assert "resume" in event["profile"]["context"]
        await console.close()

    async def test_saving_writes_the_file_and_refreshes_the_listing(
        self, url: str, core: Core, writable: Path
    ) -> None:
        console = await open_console(url)
        await console.send(
            json.dumps(
                {
                    "type": "profile.save",
                    "profile_id": "en-technical-backend",
                    "label": "Edited from the console",
                    "language": "en",
                    "mode": "technical",
                    "context": {"resume": "rewritten"},
                }
            )
        )
        listing = await drain(console, "profiles")
        assert listing["profiles"][0]["label"] == "Edited from the console"
        assert core.profiles.load("en-technical-backend").context["resume"] == (
            "rewritten"
        )
        await console.close()

    async def test_saving_creates_a_new_profile(
        self, url: str, core: Core, writable: Path
    ) -> None:
        console = await open_console(url)
        await console.send(
            json.dumps(
                {
                    "type": "profile.save",
                    "profile_id": "brand-new",
                    "label": "Brand new",
                    "language": "es",
                    "mode": "business",
                    "context": {"role": "una reunión"},
                }
            )
        )
        listing = await drain(console, "profiles")
        assert "brand-new" in {entry["id"] for entry in listing["profiles"]}
        await console.close()

    async def test_the_live_profile_cannot_be_overwritten(
        self, url: str, core: Core, writable: Path
    ) -> None:
        # Its context is already prefilled into the model's cache. Saving over
        # it would leave the console showing text the model has never seen,
        # with nothing to indicate it.
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "technical")
        await console.send(
            json.dumps(
                {
                    "type": "profile.save",
                    "profile_id": "en-technical-backend",
                    "label": "Changed mid-session",
                    "language": "en",
                    "mode": "technical",
                    "context": {"resume": "different"},
                }
            )
        )
        error = await recv_json(console)
        assert error["code"] == "bad_transition"
        assert "prefilled" in error["detail"]
        assert core.profiles.load("en-technical-backend").label != "Changed mid-session"
        await console.close()

    async def test_another_profile_can_be_edited_while_live(
        self, url: str, core: Core, writable: Path
    ) -> None:
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "technical")
        await console.send(
            json.dumps(
                {
                    "type": "profile.save",
                    "profile_id": "other",
                    "label": "Prepared for later",
                    "language": "en",
                    "mode": "conversational",
                    "context": {"notes": "for the next call"},
                }
            )
        )
        listing = await drain(console, "profiles")
        assert "other" in {entry["id"] for entry in listing["profiles"]}
        await console.close()

    async def test_an_id_that_could_escape_the_directory_is_refused(
        self, url: str, writable: Path
    ) -> None:
        console = await open_console(url)
        await console.send(
            json.dumps(
                {
                    "type": "profile.save",
                    "profile_id": "../escaped",
                    "label": "Nope",
                    "language": "en",
                    "mode": "technical",
                    "context": {"resume": "x"},
                }
            )
        )
        error = await recv_json(console)
        assert error["code"] == "malformed_message"
        assert not (writable.parent / "escaped.json").exists()
        await console.close()

    async def test_a_save_reaches_other_consoles(
        self, url: str, writable: Path
    ) -> None:
        # Two screens is a normal setup; one must not show a stale listing.
        first = await open_console(url)
        second = await open_console(url)
        await first.send(
            json.dumps(
                {
                    "type": "profile.save",
                    "profile_id": "shared",
                    "label": "Seen by both",
                    "language": "en",
                    "mode": "conversational",
                    "context": {"notes": "x"},
                }
            )
        )
        listing = await drain(second, "profiles")
        assert "shared" in {entry["id"] for entry in listing["profiles"]}
        await first.close()
        await second.close()


class TestProfileManagement:
    """Deleting, previewing and sizing profiles (the console's profile screens)."""

    @pytest.fixture
    def writable(self, tmp_path: Path, core: Core) -> Path:
        import shutil

        shutil.copy(FIXTURES / "en-technical-backend.json", tmp_path)
        shutil.copy(FIXTURES / "es-business-industrial.json", tmp_path)
        core.profiles = ProfileStore(tmp_path)
        return tmp_path

    async def test_the_listing_carries_the_size_of_each_preamble(
        self, url: str, core: Core, writable: Path
    ) -> None:
        console = await websockets.connect(f"{url}/console?token={TOKEN}")
        listing = await drain(console, "profiles")
        for entry in listing["profiles"]:
            assert entry["chars"] == len(core.profiles.load(entry["id"]).preamble())
        await console.close()

    async def test_the_budget_follows_the_declared_context(
        self, url: str, core: Core, writable: Path
    ) -> None:
        core.context_tokens = 16384
        core.memory.notes_chars = 20000
        core.memory.literal_cap_chars = 16000
        console = await websockets.connect(f"{url}/console?token={TOKEN}")
        listing = await drain(console, "profiles")
        # 16384 tokens x 4 characters, less the question memory (an estimate).
        assert listing["budget_chars"] == 16384 * 4 - 20000 - 16000
        await console.close()

    async def test_no_declared_context_means_no_budget(
        self, url: str, core: Core, writable: Path
    ) -> None:
        assert core.context_tokens == 0
        console = await websockets.connect(f"{url}/console?token={TOKEN}")
        assert "budget_chars" not in await drain(console, "profiles")
        await console.close()

    async def test_a_memory_larger_than_the_context_leaves_no_room(
        self, core: Core
    ) -> None:
        core.context_tokens = 1000
        assert core.profile_budget_chars() == 0

    async def test_delete_removes_the_file_and_tells_every_console(
        self, url: str, writable: Path
    ) -> None:
        first = await open_console(url)
        second = await open_console(url)
        await first.send(
            json.dumps({"type": "profile.delete", "profile_id": "es-business-industrial"})
        )
        for console in (first, second):
            listing = await drain(console, "profiles")
            assert {e["id"] for e in listing["profiles"]} == {"en-technical-backend"}
        assert not (writable / "es-business-industrial.json").exists()
        await first.close()
        await second.close()

    async def test_deleting_what_is_not_there_is_an_error(
        self, url: str, writable: Path
    ) -> None:
        console = await open_console(url)
        await console.send(json.dumps({"type": "profile.delete", "profile_id": "ghost"}))
        error = await drain(console, "error")
        assert error["code"] == "bad_request"
        await console.close()

    async def test_the_profile_of_the_live_session_cannot_be_deleted(
        self, url: str, writable: Path
    ) -> None:
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "technical")
        await console.send(
            json.dumps({"type": "profile.delete", "profile_id": "en-technical-backend"})
        )
        error = await drain(console, "error")
        assert error["code"] == "bad_transition"
        assert (writable / "en-technical-backend.json").exists()
        # Another one can go.
        await console.send(
            json.dumps({"type": "profile.delete", "profile_id": "es-business-industrial"})
        )
        listing = await drain(console, "profiles")
        assert {e["id"] for e in listing["profiles"]} == {"en-technical-backend"}
        await console.close()

    async def test_an_id_that_could_escape_the_directory_is_not_deleted(
        self, url: str, writable: Path
    ) -> None:
        outside = writable.parent / "outside.json"
        outside.write_text("{}")
        console = await open_console(url)
        await console.send(json.dumps({"type": "profile.delete", "profile_id": "../outside"}))
        assert (await drain(console, "error"))["code"] == "malformed_message"
        assert outside.exists()
        await console.close()

    async def test_the_preview_is_the_preamble_byte_for_byte(
        self, url: str, core: Core, writable: Path
    ) -> None:
        profile = core.profiles.load("en-technical-backend")
        console = await open_console(url)
        await console.send(
            json.dumps({"type": "profile.preview", "context": profile.context})
        )
        event = await drain(console, "preamble")
        assert event["text"] == profile.preamble()
        assert event["chars"] == len(profile.preamble())
        await console.close()

    async def test_a_draft_with_nothing_in_it_previews_as_empty(self, url: str) -> None:
        console = await open_console(url)
        await console.send(json.dumps({"type": "profile.preview", "context": {}}))
        event = await drain(console, "preamble")
        assert event == {"type": "preamble", "chars": 0, "text": ""}
        await console.close()

    async def test_a_preview_writes_nothing(self, url: str, writable: Path) -> None:
        before = sorted(p.name for p in writable.iterdir())
        console = await open_console(url)
        await console.send(
            json.dumps({"type": "profile.preview", "context": {"resume": "x"}})
        )
        await drain(console, "preamble")
        assert sorted(p.name for p in writable.iterdir()) == before
        await console.close()


class TestSessionRecording:
    @pytest.fixture
    def recorded(self, tmp_path: Path, core: Core) -> HistoryStore:
        core.history = HistoryStore(tmp_path, enabled=True)
        return core.history

    async def test_recording_is_off_unless_configured(self, url: str) -> None:
        console = await open_console(url)
        await console.send(json.dumps({"type": "sessions.request"}))
        event = await recv_json(console)
        assert event["type"] == "sessions"
        # The console shows this. A tool that quietly records conversations is
        # not one anybody should trust.
        assert event["recording"] is False
        assert event["sessions"] == []
        await console.close()

    async def test_exporting_without_recording_says_why(self, url: str) -> None:
        console = await open_console(url)
        await console.send(
            json.dumps({"type": "session.export", "session_id": "whatever"})
        )
        error = await recv_json(console)
        assert error["code"] == "history_failed"
        assert "configuration" in error["detail"]
        await console.close()

    async def test_a_session_is_written_when_it_stops(
        self, url: str, core: Core, recorded
    ) -> None:
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "technical")
        core.transcript.append("them: Why did you leave?")
        core._recording.lines.append(
            Line(lane="far", text="Why did you leave?", t=1.0, dur=2.0, seq=1)
        )
        await console.send(json.dumps({"type": "session.stop"}))
        await await_phase(console, "configured")
        assert len(recorded.list_sessions()) == 1
        await console.close()

    async def test_an_empty_session_is_not_written(
        self, url: str, core: Core, recorded
    ) -> None:
        # An empty file for every accidental start would bury the ones that
        # matter.
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "technical")
        await console.send(json.dumps({"type": "session.stop"}))
        await await_phase(console, "configured")
        assert recorded.list_sessions() == []
        await console.close()

    async def test_a_hint_is_recorded_with_the_text_that_was_shown(
        self, url: str, core: Core, recorded
    ) -> None:
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        await console.send(
            json.dumps({"type": "hint.request", "mode": "conversational"})
        )
        await drain(console, "hint.end")
        await console.send(json.dumps({"type": "session.stop"}))
        await await_phase(console, "configured")

        session_id = recorded.list_sessions()[0]["session_id"]
        hints = recorded.load(session_id).hints
        assert len(hints) == 1
        assert "Migration rollback" in hints[0].text
        assert hints[0].trigger == "manual"
        await console.close()

    async def test_an_export_renders_markdown(
        self, url: str, core: Core, recorded
    ) -> None:
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        await console.send(
            json.dumps({"type": "hint.request", "mode": "conversational"})
        )
        await drain(console, "hint.end")
        await console.send(json.dumps({"type": "session.stop"}))
        await await_phase(console, "configured")

        session_id = recorded.list_sessions()[0]["session_id"]
        await console.send(
            json.dumps({"type": "session.export", "session_id": session_id})
        )
        export = await drain(console, "export")
        assert export["markdown"].startswith("# Session ")
        assert "Migration rollback" in export["markdown"]
        await console.close()

    async def test_a_session_loads_in_full(
        self, url: str, core: Core, recorded
    ) -> None:
        from core.session.history import Line, Recording, UserNote, now

        recorded.save(
            Recording(
                session_id="2026-01-02T00-00-00Z",
                profile_id="p",
                language="en",
                mode="technical",
                started_at=now(),
                lines=[Line(lane="far", text="Hello.", t=3.0, dur=1.0, seq=1)],
                user_notes=[UserNote(note_id="n-1", text="remember", t=4.0)],
                audio={"lanes": ["mic", "far"], "rate": 16000, "t0": 0.0, "t1": 9.0, "bytes": 288000},
            )
        )
        console = await open_console(url)
        await console.send(
            json.dumps({"type": "session.load", "session_id": "2026-01-02T00-00-00Z"})
        )
        event = await drain(console, "session")
        loaded = event["session"]
        assert loaded["session_id"] == "2026-01-02T00-00-00Z"
        assert loaded["lines"][0]["t"] == 3.0
        assert loaded["user_notes"][0]["text"] == "remember"
        assert loaded["audio"]["t1"] == 9.0
        await console.close()

    async def test_loading_an_unknown_session_is_an_error(
        self, url: str, core: Core, recorded
    ) -> None:
        console = await open_console(url)
        await console.send(
            json.dumps({"type": "session.load", "session_id": "2026-01-03T00-00-00Z"})
        )
        error = await drain(console, "error")
        assert error["code"] == "history_failed"
        await console.close()

    async def test_a_recording_can_be_deleted(
        self, url: str, core: Core, recorded
    ) -> None:
        from core.session.history import Recording, now

        recorded.save(
            Recording(
                session_id="2026-01-01T00-00-00Z",
                profile_id="p",
                language="en",
                mode="technical",
                started_at=now(),
                lines=[],
            )
        )
        console = await open_console(url)
        await console.send(
            json.dumps(
                {"type": "session.delete", "session_id": "2026-01-01T00-00-00Z"}
            )
        )
        listing = await drain(console, "sessions")
        assert listing["sessions"] == []
        await console.close()

    async def test_a_session_id_that_could_escape_is_refused(
        self, url: str, recorded
    ) -> None:
        console = await open_console(url)
        await console.send(
            json.dumps({"type": "session.delete", "session_id": "../escaped"})
        )
        assert (await recv_json(console))["code"] == "malformed_message"
        await console.close()


class TestLatencyMeasurement:
    """The number M2's gate is stated in, measured in the live system.

    It was in the protocol, rendered by the console, stored in recordings and
    documented -- and nothing produced it. A field that is always absent is
    worse than a missing one: everything downstream looks finished.
    """

    async def test_a_completed_hint_reports_its_time_to_first_token(
        self, url: str, core: Core
    ) -> None:
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        await console.send(
            json.dumps({"type": "hint.request", "mode": "conversational"})
        )
        end = await drain(console, "hint.end")
        assert end["reason"] == "complete"
        assert isinstance(end["ttft_ms"], int)
        assert end["ttft_ms"] >= 0
        await console.close()

    async def test_the_clock_starts_when_the_hint_is_asked_for(
        self, url: str, core: Core
    ) -> None:
        # Not when the request reaches the model: scheduling and prompt
        # assembly are latency the user waits through too.
        core.generator.chunk_delay_s = 0.05
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        await console.send(
            json.dumps({"type": "hint.request", "mode": "conversational"})
        )
        end = await drain(console, "hint.end")
        assert end["ttft_ms"] >= 50
        await console.close()

    async def test_a_cancelled_hint_keeps_the_measurement_it_made(
        self, url: str, core: Core
    ) -> None:
        # A speculative hint that was abandoned still measured the model.
        core.generator.chunk_delay_s = 0.02
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        await console.send(
            json.dumps({"type": "hint.request", "mode": "conversational"})
        )
        start = await drain(console, "hint.start")
        await drain(console, "hint.delta")
        await console.send(
            json.dumps({"type": "hint.cancel", "hint_id": start["hint_id"]})
        )
        end = await drain(console, "hint.end")
        assert end["reason"] == "cancelled"
        assert isinstance(end["ttft_ms"], int)
        await console.close()

    async def test_the_measurement_reaches_the_recording(
        self, url: str, core: Core, tmp_path: Path
    ) -> None:
        core.history = HistoryStore(tmp_path, enabled=True)
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        await console.send(
            json.dumps({"type": "hint.request", "mode": "conversational"})
        )
        await drain(console, "hint.end")
        await console.send(json.dumps({"type": "session.stop"}))
        await await_phase(console, "configured")

        session_id = core.history.list_sessions()[0]["session_id"]
        recorded = core.history.load(session_id).hints[0]
        assert recorded.ttft_ms is not None
        await console.close()

    async def test_measurements_do_not_leak_between_hints(
        self, url: str, core: Core
    ) -> None:
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        for _ in range(3):
            await console.send(
                json.dumps({"type": "hint.request", "mode": "conversational"})
            )
            await drain(console, "hint.end")
        # Each hint cleans up after itself; a session of a hundred hints must
        # not accumulate a hundred timers.
        assert core._hint_started == {}
        assert core._hint_ttft == {}
        await console.close()


class TestRecognizerOffTheEventLoop:
    """Whisper takes hundreds of milliseconds per pass.

    Run inline, that stalls audio ingestion and the console with it. The fake
    recognizer is instant, which is exactly why no test caught this until the
    question was asked directly.
    """

    async def test_a_slow_recognizer_does_not_block_the_console(
        self, url: str, core: Core
    ) -> None:
        import time as _time

        from capture.codec import OpusEncoder

        class SlowRecognizer:
            language = "en"
            calls = 0

            def select_language(self, language) -> None: ...

            def select_vocabulary(self, terms) -> None: ...

            def warmup(self) -> None: ...

            def reset(self) -> None: ...

            def feed(self, lane, timestamp_us, pcm):
                SlowRecognizer.calls += 1
                _time.sleep(0.05)  # a tenth of a real whisper pass
                return []

            def flush(self, lane):
                return []

        core.recognizer = SlowRecognizer()
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")

        async with websockets.connect(f"{url}/capture?token={TOKEN}") as capture:
            await capture.send(
                p.Hello(session_id="s", lane="far", client="test/0.1").to_json()
            )
            await capture.recv()
            encoder = OpusEncoder()
            for index in range(4):
                await capture.send(opus_frame(encoder, index))

            # The console answers while recognition is still working. Inline,
            # this would wait for every frame to finish first.
            started = _time.perf_counter()
            await console.send(json.dumps({"type": "profiles.request"}))
            assert (await drain(console, "profiles"))["type"] == "profiles"
            assert _time.perf_counter() - started < 0.15

        await console.close()

    async def test_a_stalled_recognizer_does_not_stop_the_socket_being_read(
        self, url: str, core: Core
    ) -> None:
        # A lane that awaited the recognizer stopped reading whenever Whisper
        # was slow, the websocket library stopped answering pings with it, and
        # the client gave the lane up for dead after its keepalive timeout.
        import threading

        from capture.codec import OpusEncoder

        release = threading.Event()

        class Stalled:
            language = "en"

            def select_language(self, language) -> None: ...

            def select_vocabulary(self, terms) -> None: ...

            def warmup(self) -> None: ...

            def reset(self) -> None: ...

            def feed(self, lane, timestamp_us, pcm):
                release.wait(timeout=10)
                return []

            def flush(self, lane):
                return []

        core.recognizer = Stalled()
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        try:
            async with websockets.connect(f"{url}/capture?token={TOKEN}") as capture:
                await capture.send(
                    p.Hello(session_id="s", lane="far", client="test/0.1").to_json()
                )
                await capture.recv()
                encoder = OpusEncoder()
                for index in range(80):
                    await capture.send(opus_frame(encoder, index))
                # The recognizer has not returned from its first frame. A pong
                # still comes back, because the socket is still being read.
                pong = await capture.ping()
                await asyncio.wait_for(pong, timeout=2.0)
        finally:
            release.set()
        await console.close()

    async def test_audio_already_received_is_transcribed_before_the_lane_closes(
        self, url: str, core: Core
    ) -> None:
        import time as _time

        from capture.codec import OpusEncoder

        fed: list[int] = []

        class Counting:
            language = "en"

            def select_language(self, language) -> None: ...

            def select_vocabulary(self, terms) -> None: ...

            def warmup(self) -> None: ...

            def reset(self) -> None: ...

            def feed(self, lane, timestamp_us, pcm):
                _time.sleep(0.005)  # slow enough that frames wait in the queue
                fed.append(timestamp_us)
                return []

            def flush(self, lane):
                return []

        core.recognizer = Counting()
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        async with websockets.connect(f"{url}/capture?token={TOKEN}") as capture:
            await capture.send(
                p.Hello(session_id="s", lane="far", client="test/0.1").to_json()
            )
            await capture.recv()
            encoder = OpusEncoder()
            for index in range(40):
                await capture.send(opus_frame(encoder, index))
        for _ in range(200):  # the lane is released once its queue is worked through
            if core.state.lanes["far"] == "down":
                break
            await asyncio.sleep(0.02)
        assert core.state.lanes["far"] == "down"
        assert len(fed) == 40
        await console.close()

    async def test_the_session_takes_its_language_from_the_profile(
        self, url: str, core: Core
    ) -> None:
        # The recognizer is built once, from configuration, in English. A
        # Spanish profile must still get a Spanish recognizer; otherwise
        # whisper translates what it hears instead of transcribing it.
        assert core.recognizer.language == "en"
        console = await open_console(url)
        await go_live(console, "es-business-industrial", "es", "business")
        assert core.recognizer.language == "es"
        await console.close()

    async def test_the_model_is_loaded_before_the_session_goes_live(
        self, url: str, core: Core
    ) -> None:
        # A first run downloads the model, which takes minutes. Doing that
        # once audio is arriving looks exactly like a hang.
        order: list[str] = []

        class RecordingRecognizer:
            language = "en"

            def select_language(self, language) -> None: ...

            def select_vocabulary(self, terms) -> None: ...

            def warmup(self) -> None:
                order.append("warmup")

            def reset(self) -> None:
                order.append("reset")

            def feed(self, lane, timestamp_us, pcm):
                order.append("feed")
                return []

            def flush(self, lane):
                return []

        core.recognizer = RecordingRecognizer()
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        assert order[0] == "warmup"
        await console.close()

    async def test_the_console_is_told_while_the_model_loads(
        self, url: str, core: Core
    ) -> None:
        class SlowToLoad:
            language = "en"

            def select_language(self, language) -> None: ...

            def select_vocabulary(self, terms) -> None: ...

            def warmup(self) -> None:
                import time as _time

                _time.sleep(0.05)

            def reset(self) -> None: ...

            def feed(self, lane, timestamp_us, pcm):
                return []

            def flush(self, lane):
                return []

        core.recognizer = SlowToLoad()
        console = await open_console(url)
        await console.send(
            json.dumps(
                {
                    "type": "session.config",
                    "profile_id": "en-technical-backend",
                    "language": "en",
                    "mode": "conversational",
                }
            )
        )
        await drain(console, "state")
        await console.send(json.dumps({"type": "session.start"}))

        loading = await drain(console, "state")
        assert loading["stt"] == "loading"
        live = await await_phase(console, "live")
        assert live["stt"] == "ready"
        await console.close()


class TestWhenTheBackendsMisbehave:
    """Paths the fakes used to make unreachable.

    A stand-in that never hangs, never drops a connection and never raises
    will let a system ship with no handling for any of them. These fakes can
    now do all three.
    """

    async def test_a_model_that_never_speaks_ends_the_hint(
        self, url: str, core: Core
    ) -> None:
        # Otherwise the console says "writing…" for the rest of the call.
        core.generator.hang = True
        core.first_token_deadline_s = 0.2
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        await console.send(
            json.dumps({"type": "hint.request", "mode": "conversational"})
        )
        end = await drain(console, "hint.end")
        assert end["reason"] == "error"
        error = await drain(console, "error")
        assert error["code"] == "hint_failed"
        assert "first token" in error["detail"]
        await console.close()

    async def test_a_model_that_returns_no_content_is_an_error_not_a_hint(
        self, url: str, core: Core
    ) -> None:
        # A reasoning model with thinking on streams nothing into `content`.
        # That used to end as "complete" with empty text and no ttft.
        core.generator.hints = {"conversational": ()}
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        await console.send(
            json.dumps({"type": "hint.request", "mode": "conversational"})
        )
        end = await drain(console, "hint.end")
        assert end["reason"] == "error"
        error = await drain(console, "error")
        assert error["code"] == "hint_failed"
        assert "without any content" in error["detail"]
        await console.close()

    async def test_a_model_that_stops_mid_sentence_ends_the_hint(
        self, url: str, core: Core
    ) -> None:
        core.generator.chunk_delay_s = 0.05
        core.hint_deadline_s = 0.12
        core.first_token_deadline_s = 0.2
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        await console.send(
            json.dumps({"type": "hint.request", "mode": "conversational"})
        )
        end = await drain(console, "hint.end")
        assert end["reason"] == "error"
        await console.close()

    async def test_a_dropped_connection_is_reported_not_swallowed(
        self, url: str, core: Core
    ) -> None:
        core.generator.fail_after_chunks = 1
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        await console.send(
            json.dumps({"type": "hint.request", "mode": "conversational"})
        )
        await drain(console, "hint.delta")
        assert (await drain(console, "hint.end"))["reason"] == "error"
        assert (await drain(console, "error"))["code"] == "hint_failed"
        await console.close()

    async def test_a_failed_hint_still_records_what_it_managed(
        self, url: str, core: Core, tmp_path: Path
    ) -> None:
        # A hint that stopped halfway is evidence about the model, not nothing.
        core.history = HistoryStore(tmp_path, enabled=True)
        core.generator.fail_after_chunks = 1
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        await console.send(
            json.dumps({"type": "hint.request", "mode": "conversational"})
        )
        await drain(console, "hint.end")
        await console.send(json.dumps({"type": "session.stop"}))
        await await_phase(console, "configured")

        session_id = core.history.list_sessions()[0]["session_id"]
        recorded = core.history.load(session_id).hints[0]
        assert recorded.reason == "error"
        assert recorded.text
        await console.close()

    async def test_a_failing_recognizer_does_not_take_the_lane_down(
        self, url: str, core: Core
    ) -> None:
        # A transcription hiccup must not become a dead microphone for the
        # rest of a call.
        from capture.codec import OpusEncoder

        core.recognizer = ScriptedRecognizer(
            script=list(SCRIPT), partial_every=2, fail_on_feed=2
        )
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")

        async with websockets.connect(f"{url}/capture?token={TOKEN}") as capture:
            await capture.send(
                p.Hello(session_id="s", lane="far", client="test/0.1").to_json()
            )
            await capture.recv()
            encoder = OpusEncoder()
            for index in range(5):
                await capture.send(opus_frame(encoder, index))

            assert (await drain(console, "error"))["code"] == "stt_failed"
            # Still connected, still being fed, still accepting commands.
            await console.send(json.dumps({"type": "profiles.request"}))
            assert (await drain(console, "profiles"))["type"] == "profiles"
            assert core.state.lanes["far"] == "up"

        await console.close()

    async def test_a_speech_backend_that_cannot_warm_up_is_reported(
        self, url: str, core: Core
    ) -> None:
        # The "whisper.cpp server is not running" case: the likeliest first-run
        # mistake. It must be an error event, not a dropped connection.
        core.recognizer = ScriptedRecognizer(script=list(SCRIPT), fail_on_warmup=True)
        console = await open_console(url)
        await console.send(
            json.dumps(
                {
                    "type": "session.config",
                    "profile_id": "en-technical-backend",
                    "language": "en",
                    "mode": "conversational",
                }
            )
        )
        await drain(console, "state")
        await console.send(json.dumps({"type": "session.start"}))
        error = await drain(console, "error")
        assert error["code"] == "stt_failed"
        assert "connection refused" in error["detail"]
        # Connection still open, session still configured, retry possible.
        await console.send(json.dumps({"type": "profiles.request"}))
        await drain(console, "profiles")
        assert core.state.phase.value == "configured"
        core.recognizer.fail_on_warmup = False
        await console.send(json.dumps({"type": "session.start"}))
        await await_phase(console, "live")
        await console.close()

    async def test_a_hint_after_a_failed_one_still_works(
        self, url: str, core: Core
    ) -> None:
        # The failure must not leave the session wedged.
        core.generator.fail_after_chunks = 1
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        await console.send(
            json.dumps({"type": "hint.request", "mode": "conversational"})
        )
        await drain(console, "hint.end")

        core.generator.fail_after_chunks = None
        await console.send(
            json.dumps({"type": "hint.request", "mode": "conversational"})
        )
        assert (await drain(console, "hint.end"))["reason"] == "complete"
        await console.close()


class TestModelServerStatus:
    """`state` reported llm: "ready" unconditionally, including when nothing
    was listening. The same defect ttft_ms had: a field that never reflects
    anything is worse than a missing one."""

    class DeadGenerator:
        prefill_count = 0
        prefilled = None
        contexts: list = []

        async def prefill(self, preamble: str, language: str) -> None:
            raise ConnectionError("connection refused")

        async def stream(self, context):
            raise ConnectionError("connection refused")
            yield ""  # pragma: no cover - unreachable, satisfies the type

    async def test_an_unreachable_model_is_reported_at_session_start(
        self, url: str, core: Core
    ) -> None:
        # Not in the middle of a call, which is when the first hint would
        # otherwise have discovered it.
        core.generator = self.DeadGenerator()
        console = await open_console(url)
        await console.send(
            json.dumps(
                {
                    "type": "session.config",
                    "profile_id": "en-technical-backend",
                    "language": "en",
                    "mode": "conversational",
                }
            )
        )
        await drain(console, "state")
        await console.send(json.dumps({"type": "session.start"}))

        error = await drain(console, "error")
        assert error["code"] == "llm_unavailable"
        assert "Transcription will work" in error["detail"]
        await console.close()

    async def test_the_session_still_starts_without_a_model(
        self, url: str, core: Core
    ) -> None:
        # The audio path is still worth having, and the server may come back.
        core.generator = self.DeadGenerator()
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        assert core.state.phase.value == "live"
        await console.close()

    async def test_the_state_says_unavailable(self, url: str, core: Core) -> None:
        core.generator = self.DeadGenerator()
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        await console.send(json.dumps({"type": "profiles.request"}))
        await drain(console, "profiles")
        await console.send(json.dumps({"type": "session.stop"}))
        state = await await_phase(console, "configured")
        assert state["llm"] == "unavailable"
        await console.close()

    async def test_a_working_model_reports_ready(self, url: str, core: Core) -> None:
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        await console.send(json.dumps({"type": "session.stop"}))
        assert (await await_phase(console, "configured"))["llm"] == "ready"
        await console.close()

    async def test_a_separate_assistant_is_prefilled_with_the_same_preamble(
        self, url: str, core: Core
    ) -> None:
        # Its answers open with the hint's system message; on its own server,
        # nothing else would have put the preamble there, and without prefill
        # the generator would not even know the preamble.
        core.assistant = CannedHintGenerator()
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        assert core.assistant.prefill_count == 1
        assert core.assistant.prefilled == core.generator.prefilled
        assert core.assistant.prefilled_language == "en"
        await console.close()

    async def test_a_dead_assistant_does_not_mark_the_hint_model_unavailable(
        self, url: str, core: Core
    ) -> None:
        core.assistant = self.DeadGenerator()
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        await console.send(json.dumps({"type": "session.stop"}))
        assert (await await_phase(console, "configured"))["llm"] == "ready"
        await console.close()

    async def test_status_is_unknown_before_anything_asks(self, core: Core) -> None:
        # Honest about not knowing, rather than claiming readiness it has no
        # evidence for.
        assert json.loads(core.state_event())["llm"] == "unknown"

    async def test_a_failed_hint_marks_the_model_unavailable(
        self, url: str, core: Core
    ) -> None:
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        core.generator.fail_after_chunks = 0
        await console.send(
            json.dumps({"type": "hint.request", "mode": "conversational"})
        )
        await drain(console, "hint.end")
        await drain(console, "error")
        await console.send(json.dumps({"type": "session.stop"}))
        assert (await await_phase(console, "configured"))["llm"] == "unavailable"
        await console.close()


class TestCorruptAudio:
    async def test_a_packet_that_will_not_decode_is_reported_not_fatal(
        self, url: str, core: Core
    ) -> None:
        # A frame can be well-formed and still not be Opus -- a wrong codec, a
        # truncated packet, a client bug. One bad packet must not take the lane
        # down for the rest of a call.
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")

        async with websockets.connect(f"{url}/capture?token={TOKEN}") as capture:
            await capture.send(
                p.Hello(session_id="s", lane="far", client="test/0.1").to_json()
            )
            await capture.recv()
            await capture.send(
                p.AudioFrame(timestamp_us=1, payload=b"\xff" * 300).encode()
            )
            error = json.loads(await capture.recv())
            assert error["code"] == "decode_failed"

            # Still up, and good audio afterwards still works.
            encoder = OpusEncoder()
            await capture.send(opus_frame(encoder, 1))
            assert core.state.lanes["far"] == "up"

        await console.close()


class TestRouting:
    """The server's own routing, now that the tests drive it rather than a copy."""

    async def test_an_unknown_path_is_refused(self, url: str) -> None:
        async with websockets.connect(f"{url}/nope?token={TOKEN}") as ws:
            with pytest.raises(websockets.exceptions.ConnectionClosed):
                await ws.recv()
            assert ws.close_code == 1003

    async def test_the_console_is_served_over_http_from_the_same_port(
        self, url: str
    ) -> None:
        # One address to remember, and no CORS to configure.
        #
        # Fetched with an async client on purpose: a blocking urllib call here
        # stalls the event loop the server is running on, so it cannot answer
        # and the test deadlocks until the timeout. The same mistake the
        # recognizer was making, in a test for the fix.
        import httpx

        from core.server import CONSOLE_ROOT

        script = next((CONSOLE_ROOT / "assets").glob("*.js"))  # the build's hashed bundle
        http = url.replace("ws://", "http://")
        async with httpx.AsyncClient() as client:
            response = await client.get(f"{http}/assets/{script.name}", timeout=5)
        assert response.status_code == 200
        assert "javascript" in response.headers["content-type"]


class TestEntryPoints:
    @pytest.mark.parametrize(
        "name, target",
        [
            ("susurro-core", "core.main:main"),
            ("susurro-capture", "capture.main:main"),
            ("susurro-bench", "bench.run:main"),
        ],
    )
    def test_every_announced_command_exists(self, name: str, target: str) -> None:
        # argparse has announced these names since the beginning and nothing
        # declared them, so `susurro-core` was "command not found" in a shell
        # and in the installation guide.
        import tomllib

        root = Path(__file__).resolve().parent.parent
        config = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
        assert config["project"]["scripts"][name] == target


class TestLanesShareOneSessionTimeline:
    """D4 of AUDIT.md: each lane counted frames from its own first frame, so a
    gap became lag that never recovered and a late lane was offset against the
    other. Frames are now stamped with arrival time on the session's clock."""

    class Clock:
        now = 1000.0

        def __call__(self) -> float:
            return self.now

    class StampingRecognizer(ScriptedRecognizer):
        """Final per frame, timed by the timestamp the server handed it."""

        def feed(self, lane, timestamp_us, pcm):
            return [
                Segment(
                    lane=lane,
                    text=f"{lane}@{timestamp_us / 1e6:.1f}",
                    t=timestamp_us / 1e6,
                    final=True,
                    dur=0.02,
                )
            ]

    @staticmethod
    def frame() -> bytes:
        return bytes(FRAME_SAMPLES * 2)

    def make(self, tmp_path: Path, recognizer=None) -> tuple[Core, Clock]:
        clock = self.Clock()
        core = Core(
            profiles=ProfileStore(FIXTURES),
            recognizer=recognizer or self.StampingRecognizer(script=[]),
            generator=CannedHintGenerator(),
            token=TOKEN,
            clock=clock,
        )
        core.state.configure("en-technical-backend", "en", "conversational")
        return core, clock

    async def test_a_lane_that_connects_late_is_not_offset_against_the_other(
        self, tmp_path: Path
    ) -> None:
        from core.session.history import Recording, render_markdown

        core, clock = self.make(tmp_path)
        await core.start_session()
        core._recording = Recording(
            session_id="s", profile_id="p", language="en", mode="conversational",
            started_at="now",
        )
        for _ in range(3):
            clock.now += 1.0
            await core.route_audio("far", self.frame())
        clock.now += 1.0
        await core.route_audio("mic", self.frame())  # connects late
        clock.now += 1.0
        await core.route_audio("far", self.frame())

        spoken = [line.text for line in core._recording.lines]
        # Spoken order: far (3 s), far (4 s)... with mic between them at 4 s.
        assert [line.t for line in core._recording.lines] == sorted(
            line.t for line in core._recording.lines
        )
        exported = render_markdown(core._recording)
        positions = [exported.index(text) for text in spoken]
        assert positions == sorted(positions)
        mic = next(line for line in core._recording.lines if line.lane == "mic")
        assert mic.t >= 3.0, "a late lane must not restart at t=0"

    async def test_a_gap_advances_the_lane_clock(self, tmp_path: Path) -> None:
        seen: list[int] = []

        class Spy(self.StampingRecognizer):
            def feed(self, lane, timestamp_us, pcm):
                seen.append(timestamp_us)
                return []

        core, clock = self.make(tmp_path, Spy(script=[]))
        await core.start_session()
        await core.route_audio("far", self.frame())
        clock.now += 10.0  # frames that never arrived
        await core.route_audio("far", self.frame())
        assert seen[1] - seen[0] >= 10_000_000

    async def test_audio_after_a_gap_still_gets_partials(
        self, tmp_path: Path
    ) -> None:
        # The audit's reproduction: a 10 s gap, then real-time audio. lag_s
        # stayed at 10 and the lane shed partials for the rest of the call.
        from test_stt_whisper import FakeModel, FakeSegment

        model = FakeModel([FakeSegment("so tell me", end=99.0)])
        clock = self.Clock()
        whisper = WhisperRecognizer(
            language="en", clock=clock, partial_interval_s=1.0, max_window_s=60.0
        )
        whisper._model = model
        core, _ = self.make(tmp_path, whisper)
        core.clock = clock
        await core.start_session()
        for _ in range(50):
            clock.now += 0.02
            await core.route_audio("far", self.frame())
        before = model.calls
        clock.now += 10.0
        for _ in range(1500):  # 30 s at exactly real-time pace
            clock.now += 0.02
            await core.route_audio("far", self.frame())
        assert model.calls - before >= 25
        assert whisper.lag_s("far", core._lane_clock_us["far"]) < 1.0


class TestALongCall:
    """D7, D9 and D10 of AUDIT.md: what an hour-long call needs that a
    two-minute one does not."""

    @staticmethod
    def final(lane: str, text: str, t: float, seq: int) -> Segment:
        return Segment(lane=lane, text=text, t=t, final=True, dur=1.0, seq=seq)

    # D9 ------------------------------------------------------------------ #

    async def test_a_recording_reaches_the_disk_before_the_session_stops(
        self, url: str, core: Core, tmp_path: Path
    ) -> None:
        # A crash, Ctrl-C or power cut used to lose the whole session: the file
        # was written only by session.stop.
        core.history = HistoryStore(tmp_path, enabled=True)
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        await core.emit_segment(self.final("far", "so tell me about it", 1.0, 1))

        saved = core.history.list_sessions()
        assert len(saved) == 1
        recording = core.history.load(saved[0]["session_id"])
        assert [line.text for line in recording.lines] == ["so tell me about it"]
        assert recording.ended_at is None  # not stopped: honest about it
        await console.close()

    async def test_a_hint_is_checkpointed_when_it_ends(
        self, url: str, core: Core, tmp_path: Path
    ) -> None:
        core.history = HistoryStore(tmp_path, enabled=True)
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        core.transcript.append("them: q")
        await console.send(json.dumps({"type": "hint.request", "mode": "conversational"}))
        await drain(console, "hint.end")
        recording = core.history.load(core.history.list_sessions()[0]["session_id"])
        assert len(recording.hints) == 1
        await console.close()

    async def test_stop_still_closes_the_recording(
        self, url: str, core: Core, tmp_path: Path
    ) -> None:
        core.history = HistoryStore(tmp_path, enabled=True)
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        await core.emit_segment(self.final("far", "hello", 1.0, 1))
        await console.send(json.dumps({"type": "session.stop"}))
        await await_phase(console, "configured")
        recording = core.history.load(core.history.list_sessions()[0]["session_id"])
        assert recording.ended_at is not None
        assert len(core.history.list_sessions()) == 1  # one file, not two
        await console.close()

    # D10 ----------------------------------------------------------------- #

    async def test_a_console_that_reconnects_gets_the_transcript_back(
        self, url: str, core: Core
    ) -> None:
        first = await open_console(url)
        await go_live(first, "en-technical-backend", "en", "conversational")
        await core.emit_segment(self.final("far", "one", 1.0, 1))
        await core.emit_segment(self.final("mic", "two", 2.0, 1))
        await first.close()  # the phone's screen locked

        second = await websockets.connect(f"{url}/console?token={TOKEN}")
        seen = []
        for _ in range(12):
            event = await recv_json(second)
            seen.append(event)
            if sum(e["type"] == "transcript.final" for e in seen) == 2:
                break
        finals = [e for e in seen if e["type"] == "transcript.final"]
        assert [e["text"] for e in finals] == ["one", "two"]
        assert [e["lane"] for e in finals] == ["far", "mic"]
        await second.close()

    async def test_a_console_that_reconnects_gets_the_hint_in_flight(
        self, url: str, core: Core
    ) -> None:
        core.generator.chunk_delay_s = 0.2
        first = await open_console(url)
        await go_live(first, "en-technical-backend", "en", "conversational")
        await first.send(json.dumps({"type": "hint.request", "mode": "conversational"}))
        started = await drain(first, "hint.start")
        await drain(first, "hint.delta")
        await first.close()

        second = await websockets.connect(f"{url}/console?token={TOKEN}")
        start = await drain(second, "hint.start")
        assert start["hint_id"] == started["hint_id"]
        delta = await drain(second, "hint.delta")
        assert delta["hint_id"] == started["hint_id"]
        assert delta["text"]  # what was written so far, in one piece
        assert (await drain(second, "hint.end"))["reason"] == "complete"
        await second.close()

    async def test_a_console_before_any_session_gets_no_transcript(
        self, url: str, core: Core
    ) -> None:
        console = await open_console(url)
        await console.send(json.dumps({"type": "profiles.request"}))
        event = await drain(console, "profiles")
        assert event["type"] == "profiles"
        await console.close()

    # D7 ------------------------------------------------------------------ #

    def window_core(self, budget: int) -> Core:
        core = Core(
            profiles=ProfileStore(FIXTURES),
            recognizer=ScriptedRecognizer(script=[]),
            generator=CannedHintGenerator(),
            token=TOKEN,
            transcript_budget_chars=budget,
        )
        return core

    def test_a_short_call_sends_everything(self) -> None:
        core = self.window_core(1000)
        core.transcript.extend(["them: a", "me: b"])
        assert core.hint_window() == ("them: a", "me: b")

    def test_the_window_is_always_a_suffix_that_keeps_the_last_line(self) -> None:
        core = self.window_core(200)
        for index in range(100):
            core.transcript.append(f"them: line number {index} with some words")
            window = core.hint_window()
            assert window[-1] == core.transcript[-1]
            assert core.transcript[-len(window):] == list(window)
            assert sum(len(line) + 1 for line in window) <= 200 or len(window) == 1

    def test_the_window_moves_rarely_so_the_cache_survives_between_hints(self) -> None:
        # Trimming on every hint would move the start of the prompt each time
        # and throw the prefix cache away. It trims once, to half the budget,
        # then holds still until the budget is exceeded again.
        core = self.window_core(400)
        starts = []
        for index in range(60):
            core.transcript.append(f"them: line number {index} with some words")
            starts.append(len(core.transcript) - len(core.hint_window()))
        moves = sum(1 for a, b in zip(starts, starts[1:], strict=False) if b != a)
        # About one move per half-budget of new lines (~5 here), not one per hint.
        assert 0 < moves <= 60 // 3
        assert starts[-1] > 0

    def test_a_single_huge_line_is_still_sent(self) -> None:
        core = self.window_core(50)
        core.transcript.append("them: " + "x" * 500)
        assert len(core.hint_window()) == 1

    def test_the_window_resets_with_a_new_session(self) -> None:
        core = self.window_core(100)
        for index in range(30):
            core.transcript.append(f"them: line number {index}")
            core.hint_window()
        core.transcript.clear()
        core.reset_hint_window()
        core.transcript.append("them: fresh")
        assert core.hint_window() == ("them: fresh",)

    async def test_a_hint_in_a_long_call_gets_the_window_not_everything(
        self, url: str, core: Core
    ) -> None:
        core.transcript_budget_chars = 200
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        for index in range(80):
            core.transcript.append(f"them: line number {index} with some words")
        await console.send(json.dumps({"type": "hint.request", "mode": "conversational"}))
        await drain(console, "hint.end")
        sent = core.generator.contexts[-1].transcript
        assert 0 < len(sent) < 80
        assert sent[-1] == core.transcript[-1]
        await console.close()


# --------------------------------------------------------------------------- #
# Questions typed into the console, and the memory behind them
# --------------------------------------------------------------------------- #


async def say(core: Core, *texts: str, lane: str = "far") -> None:
    """Commit transcript lines as the recognizer would."""
    for text in texts:
        seq = len(core._finals) + 1
        await core.emit_segment(
            Segment(lane=lane, text=text, t=float(seq), final=True, dur=1.0, seq=seq)
        )


async def until(condition, timeout: float = 2.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not condition():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("condition not reached in time")
        await asyncio.sleep(0.01)


async def ask(console: websockets.ClientConnection, question: str) -> dict:
    await console.send(json.dumps({"type": "ask.request", "question": question}))
    return await drain(console, "ask.start")


class TestQuestions:
    async def test_an_answer_streams_and_completes(self, url: str, core: Core) -> None:
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        start = await ask(console, "How much was phase one?")
        # Echoed, so a second console shows the same thread.
        assert start["question"] == "How much was phase one?"
        delta = await drain(console, "ask.delta")
        assert delta["ask_id"] == start["ask_id"]
        end = await drain(console, "ask.end")
        assert end["reason"] == "complete"
        assert end["ttft_ms"] is not None
        await console.close()

    async def test_a_question_requires_a_live_session(self, url: str) -> None:
        console = await open_console(url)
        await console.send(json.dumps({"type": "ask.request", "question": "What?"}))
        error = await drain(console, "error")
        assert error["code"] == "bad_transition"
        await console.close()

    async def test_a_question_sees_the_conversation(self, url: str, core: Core) -> None:
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        await say(core, "Phase one is forty thousand.")
        await ask(console, "How much?")
        await drain(console, "ask.end")
        context = core.generator.questions[-1]
        assert context.transcript == ("them: Phase one is forty thousand.",)
        assert context.question == "How much?"
        assert context.language == "en"
        await console.close()

    async def test_a_follow_up_is_given_the_last_answer(
        self, url: str, core: Core
    ) -> None:
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        await ask(console, "How much was phase one?")
        await drain(console, "ask.end")
        await ask(console, "And phase two?")
        await drain(console, "ask.end")
        exchanges = core.generator.questions[-1].exchanges
        assert exchanges == (("How much was phase one?", "They proposed 40k for phase one.\n"),)
        await console.close()

    async def test_no_speculative_hint_while_a_question_is_answered(
        self, url: str, core: Core
    ) -> None:
        # The question wins: a speculative hint would take the model away from
        # an answer the user asked for, to write one nobody asked for yet.
        core.generator.chunk_delay_s = 0.3
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        await say(core, "So what do you think?")
        await ask(console, "What did they ask?")
        await core.speculate()
        assert core.state.active_hint is None
        await console.close()

    async def test_a_question_cancels_a_speculative_hint(
        self, url: str, core: Core
    ) -> None:
        core.generator.chunk_delay_s = 0.3
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        await say(core, "So what do you think?")
        await core.start_hint("conversational", "speculative")
        await drain(console, "hint.start")
        await console.send(json.dumps({"type": "ask.request", "question": "What?"}))
        end = await drain(console, "hint.end")
        assert end["reason"] == "cancelled"
        await drain(console, "ask.start")
        await console.close()

    async def test_a_question_does_not_cancel_a_hint_the_user_asked_for(
        self, url: str, core: Core
    ) -> None:
        core.generator.chunk_delay_s = 0.05
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        await console.send(json.dumps({"type": "hint.request", "mode": "conversational"}))
        await drain(console, "hint.start")
        await ask(console, "What?")
        end = await drain(console, "hint.end")
        assert end["reason"] == "complete"
        await console.close()

    async def test_the_hint_key_cancels_a_question_and_keeps_what_it_wrote(
        self, url: str, core: Core, tmp_path: Path
    ) -> None:
        core.history = HistoryStore(tmp_path, enabled=True)
        core.generator.chunk_delay_s = 0.2
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        await say(core, "Phase one is forty thousand.")
        await ask(console, "How much?")
        await drain(console, "ask.delta")
        await console.send(json.dumps({"type": "hint.request", "mode": "conversational"}))
        end = await drain(console, "ask.end")
        assert end["reason"] == "cancelled"
        await drain(console, "hint.end")
        await console.send(json.dumps({"type": "session.stop"}))
        await await_phase(console, "configured")
        questions = core.history.load(core.history.list_sessions()[0]["session_id"]).questions
        assert [(q.reason, q.answer) for q in questions] == [("cancelled", "They proposed ")]
        await console.close()

    async def test_stopping_ends_the_question_exactly_once(
        self, url: str, core: Core
    ) -> None:
        core.generator.chunk_delay_s = 0.3
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        start = await ask(console, "What?")
        await console.send(json.dumps({"type": "session.stop"}))
        ends = []
        for _ in range(40):
            event = await recv_json(console)
            if event["type"] == "ask.end":
                ends.append(event)
            if event["type"] == "state" and event["session"] == "configured":
                break
        assert [e["ask_id"] for e in ends] == [start["ask_id"]]
        assert core._ask_task is None
        await console.close()

    async def test_a_model_that_never_answers_ends_the_question(
        self, url: str, core: Core
    ) -> None:
        core.generator.hang = True
        core.ask_first_token_deadline_s = 0.2
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        await ask(console, "What?")
        end = await drain(console, "ask.end")
        assert end["reason"] == "error"
        error = await drain(console, "error")
        assert error["code"] == "ask_failed"
        assert "first token" in error["detail"]
        await console.close()

    async def test_a_reconnecting_console_gets_the_thread_back(
        self, url: str, core: Core
    ) -> None:
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        await ask(console, "How much?")
        await drain(console, "ask.end")

        again = await websockets.connect(f"{url}/console?token={TOKEN}")
        start = await drain(again, "ask.start")
        assert start["question"] == "How much?"
        delta = await drain(again, "ask.delta")
        assert delta["text"] == "They proposed 40k for phase one.\n"
        assert (await drain(again, "ask.end"))["reason"] == "complete"
        assert (await drain(again, "context"))["notes"] == 0
        await again.close()
        await console.close()

    async def test_a_backend_that_cannot_answer_says_so(self, url: str, core: Core) -> None:
        class HintsOnly:
            async def prefill(self, preamble, language) -> None:
                pass

            async def stream(self, context):
                yield "- hint\n"

        core.generator = HintsOnly()
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        await console.send(json.dumps({"type": "ask.request", "question": "What?"}))
        error = await drain(console, "error")
        assert error["code"] == "ask_unavailable"
        await console.close()


class TestCompaction:
    """Summaries of the oldest part of a long call, written while the model is idle."""

    @pytest.fixture(autouse=True)
    def small_memory(self, core: Core) -> None:
        # Four lines of ~40 characters cross the threshold; two make a block.
        core.memory = ConversationMemory(
            compact_chars=120, block_chars=80, notes_chars=0, literal_cap_chars=0
        )

    LINES = [f"Line {n:02d} of a long meeting about money." for n in range(8)]

    async def test_a_long_call_is_summarized_and_questions_see_the_notes(
        self, url: str, core: Core
    ) -> None:
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        await say(core, *self.LINES)
        await until(lambda: core._compact_task is None and core.memory.pending() is None)
        assert core.memory.notes, "nothing was summarized"
        await ask(console, "What was said first?")
        await drain(console, "ask.end")
        context = core.generator.questions[-1]
        assert context.notes == tuple(n.text for n in core.memory.notes)
        assert "Line 00" in core.generator.summaries[0].lines[0]
        # The first line is in a note, not repeated word for word.
        assert all("Line 00" not in line for line in context.transcript)
        assert context.transcript[-1].endswith("Line 07 of a long meeting about money.")
        await console.close()

    async def test_the_console_is_told_how_much_is_summarized(
        self, url: str, core: Core
    ) -> None:
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        await say(core, *self.LINES)
        for _ in range(80):
            event = await recv_json(console)
            if event["type"] == "context" and event["notes"] and not event["compacting"]:
                break
        else:
            raise AssertionError("no context event with notes")
        await console.close()

    async def test_a_hint_takes_the_model_from_a_summary(
        self, url: str, core: Core
    ) -> None:
        core.generator.summary_hang = True
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        await say(core, *self.LINES)
        await until(lambda: core._compact_task is not None)
        running = core._compact_task
        await console.send(json.dumps({"type": "hint.request", "mode": "conversational"}))
        end = await drain(console, "hint.end")
        assert end["reason"] == "complete"
        assert running.cancelled()
        # Tried again once the model was free, and the cache was never re-prefilled.
        await until(lambda: len(core.generator.summaries) >= 2)
        assert core.generator.prefill_count == 1
        await console.close()

    async def test_no_summary_runs_while_a_question_is_answered(
        self, url: str, core: Core
    ) -> None:
        core.generator.chunk_delay_s = 0.2
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        await ask(console, "What?")
        await say(core, *self.LINES)
        assert core._compact_task is None
        await drain(console, "ask.end")
        await until(lambda: core._compact_task is not None or core.memory.notes)
        await console.close()

    async def test_a_failing_summarizer_is_reported_once_and_retried_later(
        self, url: str, core: Core
    ) -> None:
        now = [1000.0]
        core.clock = lambda: now[0]
        core.generator.summary_fail = True
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        await say(core, *self.LINES[:5])
        error = await drain(console, "error")
        assert error["code"] == "compact_failed"
        tried = len(core.generator.summaries)
        await say(core, *self.LINES[5:])
        await asyncio.sleep(0.05)
        # Not asked again on every line while it is failing.
        assert len(core.generator.summaries) == tried
        core.generator.summary_fail = False
        now[0] += core.compact_retry_s + 1
        await say(core, "One more line.")
        await until(lambda: core.memory.notes)
        await console.close()

    async def test_notes_reach_the_recording(
        self, url: str, core: Core, tmp_path: Path
    ) -> None:
        core.history = HistoryStore(tmp_path, enabled=True)
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        await say(core, *self.LINES)
        await until(lambda: core._compact_task is None and core.memory.notes)
        notes = [n.text for n in core.memory.notes]
        await console.send(json.dumps({"type": "session.stop"}))
        await await_phase(console, "configured")
        recording = core.history.load(core.history.list_sessions()[0]["session_id"])
        assert [n.text for n in recording.notes] == notes
        await console.close()

    async def test_a_new_session_starts_with_no_memory(
        self, url: str, core: Core
    ) -> None:
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        await say(core, *self.LINES)
        await until(lambda: core.memory.notes)
        await console.send(json.dumps({"type": "session.stop"}))
        await await_phase(console, "configured")
        await console.send(json.dumps({"type": "session.start"}))
        await await_phase(console, "live")
        assert core.memory.notes == [] and core.memory.lines == []
        await console.close()


class TestHintsAuto:
    async def test_it_is_on_by_default_and_reported(self, url: str) -> None:
        ws = await websockets.connect(f"{url}/console?token={TOKEN}")
        state = await drain(ws, "state")
        assert state["hints_auto"] is True
        await ws.close()

    async def test_off_stops_speculative_hints(self, url: str, core: Core) -> None:
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        await console.send(json.dumps({"type": "hints.auto", "enabled": False}))
        assert (await drain(console, "state"))["hints_auto"] is False
        await say(core, "So what do you think?")
        await core.speculate()
        assert core.state.active_hint is None
        await console.close()

    async def test_off_still_answers_the_hint_key(self, url: str, core: Core) -> None:
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        await console.send(json.dumps({"type": "hints.auto", "enabled": False}))
        await drain(console, "state")
        await console.send(json.dumps({"type": "hint.request", "mode": "conversational"}))
        assert (await drain(console, "hint.end"))["reason"] == "complete"
        await console.close()

    async def test_off_cancels_a_speculative_hint_in_flight(
        self, url: str, core: Core
    ) -> None:
        core.generator.chunk_delay_s = 0.3
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        await say(core, "So what do you think?")
        await core.start_hint("conversational", "speculative")
        await drain(console, "hint.start")
        await console.send(json.dumps({"type": "hints.auto", "enabled": False}))
        assert (await drain(console, "hint.end"))["reason"] == "cancelled"
        await console.close()

    async def test_on_again_resumes(self, url: str, core: Core) -> None:
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        await console.send(json.dumps({"type": "hints.auto", "enabled": False}))
        await drain(console, "state")
        await console.send(json.dumps({"type": "hints.auto", "enabled": True}))
        await drain(console, "state")
        await say(core, "So what do you think?")
        await core.speculate()
        assert (await drain(console, "hint.start"))["trigger"] == "speculative"
        await console.close()


class TestUserNotes:
    @pytest.fixture
    def recorded(self, tmp_path: Path, core: Core) -> HistoryStore:
        core.history = HistoryStore(tmp_path, enabled=True)
        return core.history

    async def test_a_note_needs_a_live_session(self, url: str) -> None:
        console = await open_console(url)
        await console.send(json.dumps({"type": "note.add", "text": "fix RHI"}))
        assert (await recv_json(console))["code"] == "bad_transition"
        await console.close()

    async def test_a_note_is_stamped_on_the_session_clock(
        self, url: str, core: Core
    ) -> None:
        now = [100.0]
        core.clock = lambda: now[0]
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        now[0] = 175.5
        await console.send(json.dumps({"type": "note.add", "text": "fix RHI"}))
        note = await drain(console, "note")
        assert note["text"] == "fix RHI"
        assert note["t"] == pytest.approx(175.5 - core._session_t0)
        await console.close()

    async def test_every_console_gets_it_and_a_late_one_too(
        self, url: str, core: Core
    ) -> None:
        first = await open_console(url)
        await go_live(first, "en-technical-backend", "en", "conversational")
        second = await open_console(url)
        await first.send(json.dumps({"type": "note.add", "text": "fix RHI"}))
        assert (await drain(first, "note"))["note_id"] == "n-1"
        assert (await drain(second, "note"))["note_id"] == "n-1"
        late = await websockets.connect(f"{url}/console?token={TOKEN}")
        assert (await drain(late, "note"))["text"] == "fix RHI"
        for ws in (first, second, late):
            await ws.close()

    async def test_notes_are_recorded_even_with_nothing_said(
        self, url: str, core: Core, recorded: HistoryStore
    ) -> None:
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        await console.send(json.dumps({"type": "note.add", "text": "fix RHI"}))
        await drain(console, "note")
        await console.send(json.dumps({"type": "session.stop"}))
        await await_phase(console, "configured")
        session_id = recorded.list_sessions()[0]["session_id"]
        notes = recorded.load(session_id).user_notes
        assert [note.text for note in notes] == ["fix RHI"]
        await console.close()

    async def test_a_new_session_starts_without_the_old_notes(
        self, url: str, core: Core
    ) -> None:
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        await console.send(json.dumps({"type": "note.add", "text": "fix RHI"}))
        await drain(console, "note")
        await console.send(json.dumps({"type": "session.stop"}))
        await await_phase(console, "configured")
        await console.send(json.dumps({"type": "session.start"}))
        await await_phase(console, "live")
        assert core._user_notes == []
        await console.close()

    async def test_notes_survive_stop_without_a_recording(
        self, url: str, core: Core
    ) -> None:
        # Nothing is being recorded here (no history store): the notes live in
        # the core's memory only, and Stop must not drop them.
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        await console.send(json.dumps({"type": "note.add", "text": "fix RHI"}))
        await drain(console, "note")
        await console.send(json.dumps({"type": "session.stop"}))
        await await_phase(console, "configured")
        assert [n.text for n in core._user_notes] == ["fix RHI"]
        await console.close()

    async def test_a_console_that_connects_after_stop_is_sent_the_notes(
        self, url: str, core: Core
    ) -> None:
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        await console.send(json.dumps({"type": "note.add", "text": "fix RHI"}))
        await drain(console, "note")
        await console.send(json.dumps({"type": "session.stop"}))
        await await_phase(console, "configured")
        late = await websockets.connect(f"{url}/console?token={TOKEN}")
        event = await drain(late, "notes")
        assert event["notes"] == [{"note_id": "n-1", "text": "fix RHI", "t": core._user_notes[0].t}]
        await late.close()
        await console.close()

    async def test_a_console_with_no_notes_kept_is_sent_no_notes_event(
        self, url: str
    ) -> None:
        console = await websockets.connect(f"{url}/console?token={TOKEN}")
        await drain(console, "state")
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(console.recv(), timeout=0.3)
        await console.close()

    async def test_clearing_forgets_them_for_every_console(
        self, url: str, core: Core
    ) -> None:
        first = await open_console(url)
        await go_live(first, "en-technical-backend", "en", "conversational")
        await first.send(json.dumps({"type": "note.add", "text": "fix RHI"}))
        await drain(first, "note")
        await first.send(json.dumps({"type": "session.stop"}))
        await await_phase(first, "configured")
        second = await open_console(url)
        await first.send(json.dumps({"type": "notes.clear"}))
        assert (await drain(first, "notes"))["notes"] == []
        # The second console was greeted with the kept note before the clear.
        assert len((await drain(second, "notes"))["notes"]) == 1
        assert (await drain(second, "notes"))["notes"] == []
        assert core._user_notes == []
        await first.close()
        await second.close()

    async def test_notes_cannot_be_cleared_while_live(self, url: str, core: Core) -> None:
        console = await open_console(url)
        await go_live(console, "en-technical-backend", "en", "conversational")
        await console.send(json.dumps({"type": "note.add", "text": "fix RHI"}))
        await drain(console, "note")
        await console.send(json.dumps({"type": "notes.clear"}))
        assert (await drain(console, "error"))["code"] == "bad_transition"
        assert [n.text for n in core._user_notes] == ["fix RHI"]
        await console.close()


class TestRecordingLevels:
    """What a session writes to disk, chosen from the console (R9 of the
    console redesign): off, its transcript, or its transcript and audio."""

    class Clock:
        now = 1000.0

        def __call__(self) -> float:
            return self.now

    class StampingRecognizer(ScriptedRecognizer):
        """One final per frame, at the frame's place on the session clock."""

        def feed(self, lane, timestamp_us, pcm):
            value = int.from_bytes(pcm[:2], "little", signed=True)
            return [Segment(lane=lane, text=f"{lane} {value}", t=timestamp_us / 1e6,
                            final=True, dur=0.02)]

    class Console:
        """Enough of a connection for ``dispatch`` to answer."""

        def __init__(self) -> None:
            self.sent: list[dict] = []

        async def send(self, message: str) -> None:
            self.sent.append(json.loads(message))

        def errors(self) -> list[dict]:
            return [event for event in self.sent if event["type"] == "error"]

    @staticmethod
    def frame(value: int) -> bytes:
        return value.to_bytes(2, "little", signed=True) * FRAME_SAMPLES

    def make(self, tmp_path: Path, **history) -> tuple[Core, Clock]:
        clock = self.Clock()
        core = Core(
            profiles=ProfileStore(FIXTURES),
            recognizer=self.StampingRecognizer(script=[]),
            generator=CannedHintGenerator(),
            token=TOKEN,
            clock=clock,
            history=HistoryStore(tmp_path, **({"from_console": True} | history)),
        )
        return core, clock

    async def start(self, core: Core, record: str | None = None) -> Console:
        console = self.Console()
        await core.dispatch(
            p.SessionConfig(profile_id="en-technical-backend", language="en",
                            mode="technical", record=record),  # type: ignore[arg-type]
            console,
        )
        await core.dispatch(p.SessionStart(), console)
        return console

    async def stop(self, core: Core, console: Console) -> dict:
        await core.dispatch(p.SessionStop(), console)
        sessions = core.history.list_sessions()
        return sessions[0] if sessions else {}

    async def feed(self, core: Core, clock: Clock, lane: str, value: int,
                   seconds: float = 1.0) -> None:
        clock.now += seconds
        await core.route_audio(lane, self.frame(value))

    @staticmethod
    def wav(path: Path) -> list[int]:
        import struct
        import wave

        with wave.open(str(path), "rb") as wav:
            raw = wav.readframes(wav.getnframes())
        return list(struct.unpack(f"<{len(raw) // 2}h", raw))

    async def test_audio_lines_up_with_the_transcript(self, tmp_path: Path) -> None:
        # The whole point: a line said at t is heard at t in the file. The
        # first real meeting reviewed afterwards needed a guessed offset.
        core, clock = self.make(tmp_path)
        console = await self.start(core, "audio")
        await self.feed(core, clock, "far", 11, seconds=3.0)
        await self.feed(core, clock, "mic", 22, seconds=1.5)
        await self.feed(core, clock, "far", 33, seconds=2.0)
        entry = await self.stop(core, console)
        recording = core.history.load(entry["session_id"])
        folder = core.history.audio_dir(entry["session_id"])
        for line in recording.lines:
            samples = self.wav(folder / f"{line.lane}.wav")
            at = round(line.t * 16_000)
            assert samples[at] == int(line.text.split()[1]), line
        assert recording.audio["t0"] == 0.0
        assert recording.audio["t1"] >= 6.5
        assert entry["audio_bytes"] > 0

    async def test_the_configuration_is_the_default(self, tmp_path: Path) -> None:
        core, clock = self.make(tmp_path, enabled=True, audio=True)
        await self.start(core)
        assert json.loads(core.state_event())["recording"] == "audio"

    async def test_the_console_can_turn_it_off_for_one_session(
        self, tmp_path: Path
    ) -> None:
        core, clock = self.make(tmp_path, enabled=True, audio=True)
        console = await self.start(core, "off")
        await self.feed(core, clock, "far", 1)
        assert await self.stop(core, console) == {}
        assert list(tmp_path.iterdir()) == []

    async def test_the_choice_does_not_outlive_the_session(self, tmp_path: Path) -> None:
        core, clock = self.make(tmp_path)
        console = await self.start(core, "transcript")
        await self.stop(core, console)
        await core.dispatch(p.SessionStart(), console)
        assert json.loads(core.state_event())["recording"] == "off"

    async def test_the_configuration_can_forbid_choosing(self, tmp_path: Path) -> None:
        core, clock = self.make(tmp_path, from_console=False)
        console = await self.start(core, "audio")
        assert console.errors()[0]["code"] == "bad_request"
        assert "record_from_console" in console.errors()[0]["detail"]
        assert json.loads(core.state_event())["recording"] == "off"

    async def test_lowering_mid_call_keeps_the_session_and_what_was_written(
        self, tmp_path: Path
    ) -> None:
        core, clock = self.make(tmp_path)
        console = await self.start(core, "audio")
        await self.feed(core, clock, "far", 5)
        await core.dispatch(p.RecordingSet(level="transcript"), console)
        assert json.loads(core.state_event())["recording"] == "transcript"
        assert core.state.phase.value == "live"
        await self.feed(core, clock, "far", 6, seconds=2.0)
        entry = await self.stop(core, console)
        samples = self.wav(core.history.audio_dir(entry["session_id"]) / "far.wav")
        assert 5 in samples and 6 not in samples
        assert entry["lines"] == 2  # the transcript carried on

    async def test_lowering_to_off_closes_the_recording(self, tmp_path: Path) -> None:
        core, clock = self.make(tmp_path)
        console = await self.start(core, "transcript")
        await self.feed(core, clock, "far", 5)
        await core.dispatch(p.RecordingSet(level="off"), console)
        await self.feed(core, clock, "far", 6)
        entry = await self.stop(core, console)
        assert entry["lines"] == 1

    async def test_turned_on_late_it_keeps_what_was_already_said(
        self, tmp_path: Path
    ) -> None:
        core, clock = self.make(tmp_path)
        console = await self.start(core, "off")
        await self.feed(core, clock, "far", 5, seconds=4.0)
        await core.dispatch(p.RecordingSet(level="audio"), console)
        await self.feed(core, clock, "far", 6)
        entry = await self.stop(core, console)
        recording = core.history.load(entry["session_id"])
        assert [line.text for line in recording.lines] == ["far 5", "far 6"]
        assert recording.audio["t0"] == pytest.approx(4.0, abs=0.05)
        samples = self.wav(core.history.audio_dir(entry["session_id"]) / "far.wav")
        line = recording.lines[1]
        at = round((line.t - recording.audio["t0"]) * 16_000)
        assert samples[at] == 6

    async def test_audio_cannot_come_back_once_turned_off(self, tmp_path: Path) -> None:
        core, clock = self.make(tmp_path)
        console = await self.start(core, "audio")
        await core.dispatch(p.RecordingSet(level="transcript"), console)
        await core.dispatch(p.RecordingSet(level="audio"), console)
        assert console.errors()[-1]["code"] == "bad_request"
        assert json.loads(core.state_event())["recording"] == "transcript"

    async def test_changing_it_needs_a_live_session(self, tmp_path: Path) -> None:
        core, clock = self.make(tmp_path)
        console = self.Console()
        await core.dispatch(p.RecordingSet(level="audio"), console)
        assert console.errors()[0]["code"] == "bad_transition"

    async def test_a_full_disk_stops_the_audio_not_the_transcript(
        self, tmp_path: Path
    ) -> None:
        core, clock = self.make(tmp_path)
        core.audio_min_free_bytes = 10**18
        received: list[str] = []

        async def collect(message: str) -> None:
            received.append(message)

        core.broadcast = collect  # type: ignore[method-assign]
        console = await self.start(core, "audio")
        await until(lambda: json.loads(core.state_event())["recording"] == "transcript")
        await until(lambda: any('"history_failed"' in m for m in received))
        await self.feed(core, clock, "far", 5)
        entry = await self.stop(core, console)
        assert entry["lines"] == 1
        assert entry["audio_bytes"] == 0

    async def test_a_session_nobody_spoke_in_leaves_no_audio(self, tmp_path: Path) -> None:
        core, clock = self.make(tmp_path)
        console = await self.start(core, "audio")
        await self.stop(core, console)
        assert list(tmp_path.iterdir()) == []

    async def test_audio_can_be_deleted_and_the_transcript_kept(
        self, tmp_path: Path
    ) -> None:
        core, clock = self.make(tmp_path)
        console = await self.start(core, "audio")
        await self.feed(core, clock, "far", 5)
        entry = await self.stop(core, console)
        await core.dispatch(p.SessionDeleteAudio(session_id=entry["session_id"]), console)
        assert core.history.list_sessions()[0]["audio_bytes"] == 0
        assert core.history.list_sessions()[0]["lines"] == 1

    async def test_the_session_being_recorded_cannot_be_deleted(
        self, tmp_path: Path
    ) -> None:
        core, clock = self.make(tmp_path)
        console = await self.start(core, "audio")
        await self.feed(core, clock, "far", 5)
        session_id = core._recording.session_id
        await core.dispatch(p.SessionDeleteAudio(session_id=session_id), console)
        await core.dispatch(p.SessionDelete(session_id=session_id), console)
        assert [e["code"] for e in console.errors()] == ["bad_transition"] * 2

    async def test_the_sessions_event_says_what_the_console_may_do(
        self, tmp_path: Path
    ) -> None:
        core, _ = self.make(tmp_path, enabled=True)
        event = json.loads(core.sessions_event())
        assert event["record"] == {"default": "transcript", "from_console": True}
        assert event["disk"]["free_bytes"] > 0


class TestSessionAudioOverHttp:
    """A recorded session's audio, as one stereo file a browser can seek."""

    @pytest.fixture
    def session(self, tmp_path: Path, core: Core) -> str:
        from core.session.audio import AudioRecorder

        core.history = HistoryStore(tmp_path, from_console=True)
        recorder = AudioRecorder(core.history.audio_dir("s-1"))
        for i in range(100):
            recorder.write("mic", i * 20_000, (i).to_bytes(2, "little") * FRAME_SAMPLES)
            recorder.write("far", i * 20_000, (1000 + i).to_bytes(2, "little") * FRAME_SAMPLES)
        recorder.close()
        return "s-1"

    async def get(self, url: str, path: str, token: str | None = TOKEN, **headers):
        import httpx

        http = url.replace("ws://", "http://")
        query = f"?token={token}" if token is not None else ""
        async with httpx.AsyncClient() as client:
            return await client.get(f"{http}{path}{query}", headers=headers, timeout=5)

    async def test_a_range_is_served(self, url: str, session: str) -> None:
        response = await self.get(url, f"/sessions/{session}/audio.wav", Range="bytes=0-99")
        assert response.status_code == 206
        assert response.headers["content-type"] == "audio/wav"
        assert response.headers["accept-ranges"] == "bytes"
        total = 44 + 100 * FRAME_SAMPLES * 4
        assert response.headers["content-range"] == f"bytes 0-99/{total}"
        assert response.content[:4] == b"RIFF"
        assert len(response.content) == 100

    async def test_left_is_the_mic_and_right_the_far_side(
        self, url: str, session: str
    ) -> None:
        import struct

        # Sample frame 50 of the mic lane holds 50; of the far lane, 1050.
        start = 44 + 50 * FRAME_SAMPLES * 4
        response = await self.get(
            url, f"/sessions/{session}/audio.wav", Range=f"bytes={start}-{start + 3}"
        )
        assert struct.unpack("<2h", response.content) == (50, 1050)

    async def test_seeking_does_not_send_the_whole_file(
        self, url: str, session: str
    ) -> None:
        from core.server import AUDIO_CHUNK_BYTES

        response = await self.get(url, f"/sessions/{session}/audio.wav", Range="bytes=44-")
        assert response.status_code == 206
        assert len(response.content) <= AUDIO_CHUNK_BYTES

    async def test_no_range_starts_at_the_beginning(self, url: str, session: str) -> None:
        response = await self.get(url, f"/sessions/{session}/audio.wav")
        assert response.status_code == 206
        assert response.headers["content-range"].startswith("bytes 0-")

    async def test_a_suffix_range(self, url: str, session: str) -> None:
        response = await self.get(url, f"/sessions/{session}/audio.wav", Range="bytes=-10")
        total = 44 + 100 * FRAME_SAMPLES * 4
        assert response.headers["content-range"] == f"bytes {total - 10}-{total - 1}/{total}"

    @pytest.mark.parametrize("header", ["bytes=999999999-", "bytes=10-5", "items=0-1", "bytes=-"])
    async def test_an_unsatisfiable_range(self, url: str, session: str, header: str) -> None:
        response = await self.get(url, f"/sessions/{session}/audio.wav", Range=header)
        assert response.status_code == 416
        assert response.headers["content-range"].startswith("bytes */")

    @pytest.mark.parametrize("token", [None, "wrong"])
    async def test_the_token_is_required(self, url: str, session: str, token) -> None:
        response = await self.get(url, f"/sessions/{session}/audio.wav", token=token)
        assert response.status_code == 401
        assert response.content == b""

    @pytest.mark.parametrize(
        "path", ["/sessions/nope/audio.wav", "/sessions/../audio.wav",
                 "/sessions/s-1/mic.wav", "/sessions/s-1/../../core.toml"],
    )
    async def test_nothing_else_is_served(self, url: str, session: str, path: str) -> None:
        response = await self.get(url, path)
        assert response.status_code == 404

    async def test_without_recording_there_is_nothing(self, url: str, core: Core) -> None:
        response = await self.get(url, "/sessions/s-1/audio.wav")
        assert response.status_code == 404
