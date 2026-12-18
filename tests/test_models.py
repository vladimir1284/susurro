"""Models from the console: the overlay, where an endpoint is, and the core
rebuilding its backends without a restart.

No model servers: the checks talk to ``httpx.MockTransport`` fakes, as in
``test_check.py``, and the backends are the shipped fakes or are constructed
without connecting (constructing one never opens a connection).
"""

from __future__ import annotations

import asyncio
import json
import logging
import stat
import threading
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
import websockets

from core import protocol as p
from core.factory import ModelsError
from core.llm.fake import CannedHintGenerator
from core.llm.openai_compat import OpenAICompatGenerator
from core.models_config import ModelSettings, locality, overlay_path
from core.server import Core, serve_core
from core.session.profiles import ProfileStore
from core.stt.fake import ScriptedRecognizer
from core.stt.whispercpp import WhisperCppRecognizer

FIXTURES = Path(__file__).parent / "fixtures" / "profiles"
TOKEN = "test-token"

TOML = {
    "stt": {"backend": "fake", "language": "en"},
    "llm": {
        "backend": "fake", "context_tokens": 8192,
        "memory_notes_chars": 1000, "transcript_budget_chars": 9000,
    },
}
LOCAL_LLM = {"backend": "openai", "base_url": "http://127.0.0.1:8080", "model": "local"}


def never_resolve(host: str) -> list[str]:
    raise AssertionError(f"resolved {host} although it was not a name")


# --------------------------------------------------------------------------- #
# Where an endpoint is
# --------------------------------------------------------------------------- #


class TestLocality:
    @pytest.mark.parametrize(
        "url",
        [
            "http://127.0.0.1:8080", "http://localhost:8080", "http://[::1]:8080",
            "http://10.1.2.3", "http://172.20.0.5", "http://192.168.1.20:11434",
            "http://169.254.10.1", "http://100.101.102.103",  # Tailscale (CGNAT)
            "http://[fd7a:115c:a1e0::1]:8080",  # Tailscale IPv6, unique local
            "http://[fe80::1]",
        ],
    )
    def test_this_machine_s_networks_are_local(self, url: str) -> None:
        assert locality(url, never_resolve) == "local"

    @pytest.mark.parametrize(
        "url",
        ["http://8.8.8.8", "https://203.0.113.9", "http://[2001:db8::1]", "http://172.32.0.1",
         "http://100.128.0.1"],
    )
    def test_public_addresses_are_remote(self, url: str) -> None:
        assert locality(url, never_resolve) == "remote"

    def test_a_name_is_local_only_if_every_address_is(self) -> None:
        assert locality("http://mac-mini.local:8080", lambda h: ["192.168.1.20"]) == "local"
        mixed = lambda h: ["192.168.1.20", "93.184.216.34"]  # noqa: E731
        assert locality("http://box:8080", mixed) == "remote"

    def test_a_name_that_does_not_resolve_is_remote(self) -> None:
        def fails(host: str) -> list[str]:
            raise OSError("no such host")

        assert locality("http://nowhere.invalid", fails) == "remote"

    def test_nothing_to_reach_is_local(self) -> None:
        assert locality(None) == "local"


# --------------------------------------------------------------------------- #
# The overlay
# --------------------------------------------------------------------------- #


class TestOverlayPath:
    def test_default_is_the_state_directory(self, monkeypatch, tmp_path: Path) -> None:
        monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
        assert overlay_path("") == tmp_path / "susurro" / "models.json"
        assert overlay_path(None) == tmp_path / "susurro" / "models.json"

    def test_false_keeps_nothing_and_a_string_is_a_path(self, tmp_path: Path) -> None:
        assert overlay_path(False) is None
        assert overlay_path(str(tmp_path / "m.json")) == tmp_path / "m.json"


class TestModelSettings:
    def settings(self, tmp_path: Path, toml: dict | None = None) -> ModelSettings:
        return ModelSettings.load(toml if toml is not None else TOML, tmp_path / "models.json")

    def test_without_an_overlay_the_file_is_what_counts(self, tmp_path: Path) -> None:
        settings = self.settings(tmp_path)
        assert settings.effective() == TOML
        assert settings.overlay_state() == "none"
        assert settings.source("llm") == "toml"
        assert settings.source("assistant") == "default"

    def test_the_overlay_wins_for_model_keys_only(self, tmp_path: Path) -> None:
        settings = self.settings(tmp_path)
        overlay = settings.staged({"backend": "fake"}, {**LOCAL_LLM, "context_tokens": 16384}, None)
        settings.commit(overlay)
        llm = settings.effective()["llm"]
        assert llm["backend"] == "openai" and llm["context_tokens"] == 16384
        # Not about which model answers: still from the file.
        assert llm["memory_notes_chars"] == 1000 and llm["transcript_budget_chars"] == 9000
        assert settings.source("llm") == "overlay"
        assert settings.overlay_state() == "active"

    def test_a_null_assistant_removes_the_file_s_section(self, tmp_path: Path) -> None:
        toml = {**TOML, "assistant": {"base_url": "http://127.0.0.1:9090"}}
        settings = self.settings(tmp_path, toml)
        settings.commit(settings.staged({"backend": "fake"}, {"backend": "fake"}, None))
        assert "assistant" not in settings.effective()

    def test_the_file_is_written_atomically_owner_only_and_survives_a_restart(
        self, tmp_path: Path
    ) -> None:
        settings = self.settings(tmp_path)
        settings.commit(settings.staged({"backend": "fake"}, {**LOCAL_LLM, "api_key": "sk-1"}, None))
        path = tmp_path / "models.json"
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert not list(tmp_path.glob(".models-*"))  # no temporary left behind
        again = self.settings(tmp_path)
        assert again.effective()["llm"]["api_key"] == "sk-1"

    def test_reset_goes_back_to_the_file(self, tmp_path: Path) -> None:
        settings = self.settings(tmp_path)
        settings.commit(settings.staged({"backend": "fake"}, LOCAL_LLM, None))
        settings.reset()
        assert not (tmp_path / "models.json").exists()
        assert settings.effective() == TOML

    def test_a_broken_overlay_is_ignored_and_left_alone(self, tmp_path: Path, caplog) -> None:
        path = tmp_path / "models.json"
        path.write_text("{not json")
        with caplog.at_level(logging.WARNING, logger="susurro.models"):
            settings = self.settings(tmp_path)
        assert settings.effective() == TOML
        assert path.read_text() == "{not json"
        assert "ignoring the model overlay" in caplog.text

    def test_not_persisting_keeps_changes_in_memory(self, tmp_path: Path) -> None:
        settings = ModelSettings.load(TOML, None)
        settings.commit(settings.staged({"backend": "fake"}, LOCAL_LLM, None))
        assert settings.effective()["llm"]["backend"] == "openai"
        assert settings.overlay_state() == "off"
        assert list(tmp_path.iterdir()) == []

    def test_an_api_key_left_out_is_kept_empty_removes_it_text_replaces_it(
        self, tmp_path: Path
    ) -> None:
        settings = self.settings(tmp_path, {**TOML, "llm": {**LOCAL_LLM, "api_key": "sk-old"}})
        kept = settings.staged({"backend": "fake"}, LOCAL_LLM, None)
        assert kept["llm"]["api_key"] == "sk-old"
        removed = settings.staged({"backend": "fake"}, {**LOCAL_LLM, "api_key": ""}, None)
        assert removed["llm"]["api_key"] == ""
        replaced = settings.staged({"backend": "fake"}, {**LOCAL_LLM, "api_key": "sk-new"}, None)
        assert replaced["llm"]["api_key"] == "sk-new"

    def test_a_removed_questions_key_is_not_inherited_from_hints(self, tmp_path: Path) -> None:
        settings = self.settings(tmp_path, {**TOML, "llm": {**LOCAL_LLM, "api_key": "sk-hints"}})
        overlay = settings.staged(
            {"backend": "fake"}, LOCAL_LLM, {**LOCAL_LLM, "base_url": "http://10.0.0.2:8080", "api_key": ""}
        )
        from core.factory import assistant_config

        assert assistant_config(settings.effective(overlay))["api_key"] == ""

    def test_what_the_console_sees_never_holds_a_key(self, tmp_path: Path) -> None:
        settings = self.settings(tmp_path, {**TOML, "llm": {**LOCAL_LLM, "api_key": "sk-secret"}})
        public = settings.public({"llm": "local"})
        assert "api_key" not in public["llm"] and public["llm"]["api_key_set"] is True
        assert "sk-secret" not in json.dumps(public)
        assert public["assistant"] is None


# --------------------------------------------------------------------------- #
# The wire
# --------------------------------------------------------------------------- #


class TestParsing:
    def save(self, **fields) -> dict:
        return {"type": "models.save", "stt": {"backend": "fake"}, "llm": dict(LOCAL_LLM),
                "assistant": None, **fields}

    def test_a_save_parses(self) -> None:
        command = p.parse_console_command(json.dumps(self.save(confirm_remote=True)))
        assert isinstance(command, p.ModelsSave)
        assert command.llm["model"] == "local" and command.confirm_remote is True

    @pytest.mark.parametrize(
        "llm",
        [
            {"backend": "openai", "base_url": "http://h:1", "model": ""},
            {"backend": "openai", "base_url": "http://h:1", "model": "m", "temperature": 2.5},
            {"backend": "openai", "base_url": "http://h:1", "model": "m", "temperature": True},
            {"backend": "openai", "base_url": "http://h:1", "model": "m", "context_tokens": 0},
            {"backend": "openai", "base_url": "http://user:pw@h:1", "model": "m"},
            {"backend": "openai", "base_url": "http://h:1/v1", "model": "m"},
            {"backend": "openai", "base_url": "file:///etc/passwd", "model": "m"},
            {"backend": "openai", "base_url": "http://h:1", "model": "m", "language": "en"},
            {"backend": "telepathy"},
            {"backend": "fake", "base_url": "http://h:1"},
        ],
    )
    def test_a_bad_slot_is_refused(self, llm: dict) -> None:
        with pytest.raises(p.MalformedMessage):
            p.parse_console_command(json.dumps(self.save(llm=llm)))

    def test_language_is_the_profile_s_not_the_model_s(self) -> None:
        with pytest.raises(p.MalformedMessage):
            p.parse_console_command(json.dumps(self.save(stt={"backend": "fake", "language": "es"})))

    def test_context_tokens_belongs_to_the_hint_model(self) -> None:
        assistant = {**LOCAL_LLM, "context_tokens": 4096}
        with pytest.raises(p.MalformedMessage):
            p.parse_console_command(json.dumps(self.save(assistant=assistant)))

    def test_assistant_must_be_said(self) -> None:
        raw = self.save()
        del raw["assistant"]
        with pytest.raises(p.MalformedMessage, match="assistant"):
            p.parse_console_command(json.dumps(raw))

    def test_confirm_remote_is_a_boolean(self) -> None:
        with pytest.raises(p.MalformedMessage):
            p.parse_console_command(json.dumps(self.save(confirm_remote="yes")))

    def test_a_check_draft_is_parsed_slot_by_slot(self) -> None:
        command = p.parse_console_command(
            '{"type":"models.check","draft":{"llm":' + json.dumps(LOCAL_LLM) + ',"assistant":null}}'
        )
        assert command == p.ModelsCheck(draft={"llm": LOCAL_LLM, "assistant": None})
        assert p.parse_console_command('{"type":"models.check"}') == p.ModelsCheck(draft={})
        with pytest.raises(p.MalformedMessage):
            p.parse_console_command('{"type":"models.check","draft":{"vad":{}}}')

    def test_the_event_refuses_to_carry_a_key(self) -> None:
        with pytest.raises(p.MalformedMessage):
            p.models(editable=True, overlay="none", stt={}, llm={"api_key": "x"},
                     assistant=None, context_tokens=0, profile_budget_chars=None)


# --------------------------------------------------------------------------- #
# The core
# --------------------------------------------------------------------------- #


def completion_transport(gate: threading.Event | None = None) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if gate is not None:
            gate.wait(timeout=10)
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "gemma-test"}]})
        return httpx.Response(200, json={"choices": [{"message": {"content": "ready"}}]})

    return httpx.MockTransport(handler)


@pytest.fixture
def settings(tmp_path: Path) -> ModelSettings:
    return ModelSettings.load(TOML, tmp_path / "state" / "models.json")


@pytest.fixture
async def core(settings: ModelSettings) -> Core:
    return Core(
        profiles=ProfileStore(FIXTURES),
        recognizer=ScriptedRecognizer(script=[]),
        generator=CannedHintGenerator(),
        token=TOKEN,
        models=settings,
        context_tokens=8192,
        probe_transport=completion_transport(),
    )


@pytest.fixture
async def url(core: Core) -> AsyncIterator[str]:
    async with serve_core(core, "127.0.0.1", 0) as server:
        yield f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}"


async def connect(url: str) -> websockets.ClientConnection:
    ws = await websockets.connect(f"{url}/console?token={TOKEN}")
    await until(ws, "state")
    return ws


async def until(ws: websockets.ClientConnection, kind: str, limit: int = 20) -> dict:
    for _ in range(limit):
        event = json.loads(await asyncio.wait_for(ws.recv(), 5))
        if event["type"] == kind:
            return event
    raise AssertionError(f"no {kind!r}")


def save(llm: dict | None = None, **fields) -> str:
    return json.dumps({"type": "models.save", "stt": {"backend": "fake"},
                       "llm": llm or dict(LOCAL_LLM), "assistant": None, **fields})


class TestGreeting:
    async def test_a_console_is_told_the_models_between_profiles_and_state(self, url: str) -> None:
        async with websockets.connect(f"{url}/console?token={TOKEN}") as ws:
            kinds = [json.loads(await ws.recv())["type"] for _ in range(3)]
        assert kinds == ["profiles", "models", "state"]

    async def test_the_event_describes_the_file(self, url: str) -> None:
        ws = await connect(url)
        await ws.send('{"type":"models.request"}')
        event = await until(ws, "models")
        assert event["editable"] is True and event["overlay"] == "none"
        assert event["llm"]["backend"] == "fake" and event["llm"]["source"] == "toml"
        assert event["context_tokens"] == 8192 and event["assistant"] is None
        await ws.close()


class TestSave:
    async def test_saving_swaps_the_backends_and_writes_the_overlay(
        self, url: str, core: Core, settings: ModelSettings
    ) -> None:
        ws = await connect(url)
        await ws.send(save({**LOCAL_LLM, "context_tokens": 16384},
                           stt={"backend": "whispercpp", "base_url": "http://127.0.0.1:8081"}))
        event = await until(ws, "models")
        assert event["llm"]["backend"] == "openai" and event["llm"]["source"] == "overlay"
        assert event["llm"]["locality"] == "local"
        assert isinstance(core.generator, OpenAICompatGenerator)
        assert isinstance(core.recognizer, WhisperCppRecognizer)
        assert core.context_tokens == 16384
        profiles = await until(ws, "profiles")
        assert profiles["budget_chars"] == 16384 * 4 - core.memory.notes_chars - core.memory.literal_cap_chars
        state = await until(ws, "state")
        assert state["llm"] == "unknown"
        assert settings.path is not None and settings.path.exists()
        await ws.close()

    async def test_every_console_hears_of_it(self, url: str) -> None:
        first, second = await connect(url), await connect(url)
        await first.send(save())
        assert (await until(second, "models"))["llm"]["backend"] == "openai"
        await first.close()
        await second.close()

    async def test_an_unchanged_slot_keeps_its_backend(self, url: str, core: Core) -> None:
        recognizer = core.recognizer
        ws = await connect(url)
        await ws.send(save())
        await until(ws, "models")
        assert core.recognizer is recognizer
        await ws.close()

    async def test_refused_during_a_call(self, url: str, core: Core) -> None:
        ws = await connect(url)
        await ws.send('{"type":"session.config","profile_id":"en-technical-backend","language":"en","mode":"technical"}')
        await until(ws, "state")
        await ws.send('{"type":"session.start"}')
        for _ in range(10):
            if (await until(ws, "state"))["session"] == "live":
                break
        await ws.send(save())
        error = await until(ws, "error")
        assert error["code"] == "bad_transition" and "Stop the session" in error["detail"]
        assert isinstance(core.generator, CannedHintGenerator)
        await ws.close()

    async def test_refused_when_it_arrives_while_the_call_starts(self, url: str, core: Core) -> None:
        # Warmup is not yet live: without the models lock a save sent now would
        # pass the check and swap the backends once warmup let go of them.
        gate = threading.Event()
        core.recognizer.warmup = lambda: gate.wait(5)  # type: ignore[method-assign]
        caller, other = await connect(url), await connect(url)
        await caller.send('{"type":"session.config","profile_id":"en-technical-backend","language":"en","mode":"technical"}')
        await until(caller, "state")
        await caller.send('{"type":"session.start"}')
        for _ in range(100):
            if core._stt_status == "loading":
                break
            await asyncio.sleep(0.02)
        await other.send(save())
        await asyncio.sleep(0.1)
        gate.set()
        error = await until(other, "error")
        assert error["code"] == "bad_transition"
        assert isinstance(core.generator, CannedHintGenerator)
        await caller.close()
        await other.close()

    async def test_refused_when_not_editable(self, url: str, core: Core) -> None:
        core.models_editable = False
        ws = await connect(url)
        await ws.send(save())
        assert (await until(ws, "error"))["code"] == "bad_request"
        await ws.send('{"type":"models.reset"}')
        assert (await until(ws, "error"))["code"] == "bad_request"
        await ws.close()

    async def test_a_remote_endpoint_needs_confirmation(
        self, url: str, core: Core, settings: ModelSettings, caplog
    ) -> None:
        remote = {**LOCAL_LLM, "base_url": "http://8.8.8.8:8080"}
        ws = await connect(url)
        await ws.send(save(remote))
        error = await until(ws, "error")
        assert error["code"] == "bad_request" and "confirmation" in error["detail"]
        assert isinstance(core.generator, CannedHintGenerator)
        assert settings.path is not None and not settings.path.exists()
        with caplog.at_level(logging.WARNING, logger="susurro.core"):
            await ws.send(save(remote, confirm_remote=True))
            event = await until(ws, "models")
        assert event["llm"]["locality"] == "remote"
        assert "outside this machine's networks" in caplog.text
        await ws.close()

    async def test_a_failed_build_keeps_the_old_models(
        self, url: str, core: Core, settings: ModelSettings, monkeypatch
    ) -> None:
        def broken(config):
            raise ModelsError("cannot build it")

        monkeypatch.setattr("core.server.build_generator", broken)
        ws = await connect(url)
        await ws.send(save())
        error = await until(ws, "error")
        assert error["code"] == "models_failed"
        assert isinstance(core.generator, CannedHintGenerator)
        assert settings.path is not None and not settings.path.exists()
        await ws.close()

    async def test_an_unwritable_overlay_keeps_the_old_models(
        self, url: str, core: Core, settings: ModelSettings
    ) -> None:
        assert settings.path is not None
        settings.path.parent.mkdir(parents=True)
        settings.path.mkdir()  # a directory where the file should go
        ws = await connect(url)
        await ws.send(save())
        assert (await until(ws, "error"))["code"] == "models_failed"
        assert isinstance(core.generator, CannedHintGenerator)
        await ws.close()

    async def test_the_key_goes_nowhere_but_the_file(
        self, url: str, core: Core, settings: ModelSettings, caplog
    ) -> None:
        ws = await connect(url)
        with caplog.at_level(logging.DEBUG):
            await ws.send(save({**LOCAL_LLM, "api_key": "sk-very-secret"}))
            event = await until(ws, "models")
        assert event["llm"]["api_key_set"] is True
        assert "sk-very-secret" not in json.dumps(event)
        assert "sk-very-secret" not in caplog.text
        assert settings.path is not None and "sk-very-secret" in settings.path.read_text()
        await ws.close()

    async def test_reset_goes_back_to_the_file(self, url: str, core: Core, settings: ModelSettings) -> None:
        ws = await connect(url)
        await ws.send(save())
        await until(ws, "models")
        await ws.send('{"type":"models.reset"}')
        event = await until(ws, "models")
        assert event["llm"]["backend"] == "fake" and event["overlay"] == "none"
        assert isinstance(core.generator, CannedHintGenerator)
        assert core.context_tokens == 8192
        await ws.close()


class TestCheck:
    async def test_a_check_answers_the_console_that_asked(self, url: str) -> None:
        ws = await connect(url)
        draft = {"llm": LOCAL_LLM}
        await ws.send(json.dumps({"type": "models.check", "draft": draft}))
        event = await until(ws, "models.checked")
        results = {r["slot"]: r for r in event["results"]}
        assert results["llm"]["status"] == "ok" and "gemma-test" in results["llm"]["detail"]
        assert results["stt"]["status"] == "warn"  # the fake recognizer
        assert results["assistant"]["detail"] == "answered by the hint model"
        await ws.close()

    async def test_a_thinking_model_fails_the_check(self, url: str, core: Core) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            message = {"content": "", "reasoning_content": "Let me think"}
            return httpx.Response(200, json={"choices": [{"message": message}]})

        core.probe_transport = httpx.MockTransport(handler)
        ws = await connect(url)
        await ws.send(json.dumps({"type": "models.check", "draft": {"llm": LOCAL_LLM}}))
        results = {r["slot"]: r for r in (await until(ws, "models.checked"))["results"]}
        assert results["llm"]["status"] == "fail" and "--reasoning off" in results["llm"]["detail"]
        await ws.close()

    async def test_other_commands_are_answered_while_it_runs_and_one_runs_at_a_time(
        self, url: str, core: Core
    ) -> None:
        gate = threading.Event()
        core.probe_transport = completion_transport(gate)
        ws = await connect(url)
        try:
            await ws.send(json.dumps({"type": "models.check", "draft": {"llm": LOCAL_LLM}}))
            await ws.send('{"type":"profiles.request"}')
            await until(ws, "profiles")
            await ws.send('{"type":"models.check"}')
            error = await until(ws, "error")
            assert error["code"] == "bad_request" and "already running" in error["detail"]
        finally:
            gate.set()
        await until(ws, "models.checked")
        await ws.close()

    async def test_it_is_dropped_when_the_console_goes_away(self, url: str, core: Core) -> None:
        gate = threading.Event()
        core.probe_transport = completion_transport(gate)
        ws = await connect(url)
        await ws.send(json.dumps({"type": "models.check", "draft": {"llm": LOCAL_LLM}}))
        for _ in range(50):
            if core._check_task is not None:
                break
            await asyncio.sleep(0.02)
        task = core._check_task
        assert task is not None
        await ws.close()
        for _ in range(100):
            if task.done():
                break
            await asyncio.sleep(0.02)
        gate.set()
        assert task.cancelled()


class TestStartup:
    def test_main_builds_from_the_overlay(self, tmp_path: Path, monkeypatch) -> None:
        import core.main as main

        overlay = tmp_path / "models.json"
        overlay.write_text(json.dumps({"llm": LOCAL_LLM}))
        config = tmp_path / "core.toml"
        config.write_text(f'[server]\nmodels_overlay = "{overlay}"\nmodels_editable = false\n')
        built: dict = {}

        async def fake_run(core, host, port, console):
            built["core"] = core

        monkeypatch.setattr(main, "run", fake_run)
        assert main.main(["--config", str(config), "--profiles", str(FIXTURES)]) == 0
        core = built["core"]
        assert isinstance(core.generator, OpenAICompatGenerator)
        assert core.models_editable is False
        assert core.models.source("llm") == "overlay"
