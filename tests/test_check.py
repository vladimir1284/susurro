"""``susurro-core --check`` (``core.check``).

Each test is a way a real setup has been broken, and what the check must say
about it. The model servers are mocked at the HTTP layer with the shapes
llama-server and whisper-server actually return.
"""

from __future__ import annotations

import io
import json
from pathlib import Path

import httpx
import pytest

from core.check import (
    FAIL,
    OK,
    WARN,
    Result,
    check_llm,
    check_profiles,
    check_server,
    check_stt,
    check_vad,
    report,
    run_checks,
)
from core.main import main

FIXTURES = Path(__file__).parent / "fixtures" / "profiles"
OPENAI = {"backend": "openai", "base_url": "http://llm:8080"}


def completion(content: str | None, reasoning: str | None = None) -> dict:
    message: dict = {"role": "assistant", "content": content}
    if reasoning is not None:
        message["reasoning_content"] = reasoning
    return {"choices": [{"index": 0, "message": message, "finish_reason": "length"}]}


def llm_transport(body: dict, models: dict | None = None) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/models":
            return httpx.Response(200, json=models or {"data": [{"id": "gemma.gguf"}]})
        assert request.url.path == "/v1/chat/completions"
        assert json.loads(request.content)["stream"] is False
        return httpx.Response(200, json=body)

    return httpx.MockTransport(handler)


def refused(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("Connection refused", request=request)


class TestTheHintModel:
    def test_a_model_that_answers_passes(self) -> None:
        result = check_llm("hints", OPENAI, llm_transport(completion("ready")))
        assert result.status == OK
        assert "gemma.gguf" in result.detail

    def test_reasoning_left_on_fails_and_says_how_to_fix_it(self) -> None:
        # 2026-11-18: 108 hints "completed" with empty text, because every
        # token went to reasoning_content. Nothing in the server's log said so.
        result = check_llm(
            "hints", OPENAI, llm_transport(completion("", reasoning="The user wants"))
        )
        assert result.status == FAIL
        assert "--reasoning off" in result.detail

    def test_thinking_inline_in_the_content_fails_too(self) -> None:
        # A server that does not split reasoning out puts it in content.
        result = check_llm("hints", OPENAI, llm_transport(completion("<think>Okay")))
        assert result.status == FAIL
        assert "--reasoning off" in result.detail

    def test_an_empty_answer_fails(self) -> None:
        result = check_llm("hints", OPENAI, llm_transport(completion(None)))
        assert result.status == FAIL

    def test_a_server_that_is_not_there_fails_with_a_hint_about_the_tunnel(self) -> None:
        result = check_llm("hints", OPENAI, httpx.MockTransport(refused))
        assert result.status == FAIL
        assert "tunnel" in result.detail

    def test_a_server_that_lists_no_models_still_passes(self) -> None:
        # /v1/models is only for the report; Ollama and others differ.
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/v1/models":
                return httpx.Response(404)
            return httpx.Response(200, json=completion("ready"))

        result = check_llm("hints", OPENAI, httpx.MockTransport(handler))
        assert result.status == OK
        assert "model unknown" in result.detail

    def test_the_api_key_is_sent(self) -> None:
        seen: list[str | None] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request.headers.get("authorization"))
            return httpx.Response(200, json=completion("ready"))

        check_llm("hints", {**OPENAI, "api_key": "s3cret"}, httpx.MockTransport(handler))
        assert seen and all(value == "Bearer s3cret" for value in seen)

    def test_the_fake_backend_is_a_warning(self) -> None:
        assert check_llm("hints", {}).status == WARN


class TestSpeech:
    def test_whisper_server_that_decodes_passes(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            assert request.url.path == "/inference"
            return httpx.Response(200, json={"text": "", "segments": []})

        result = check_stt(
            {"backend": "whispercpp", "base_url": "http://stt:8081"},
            set(),
            httpx.MockTransport(handler),
        )
        assert result.status == OK

    def test_something_else_on_the_port_fails(self) -> None:
        # whisper-server answers any GET with a page, so reaching the port
        # proves nothing; a decode does.
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"status": "ok"})

        result = check_stt({"backend": "whispercpp"}, set(), httpx.MockTransport(handler))
        assert result.status == FAIL

    def test_whisper_server_down_fails(self) -> None:
        result = check_stt({"backend": "whispercpp"}, set(), httpx.MockTransport(refused))
        assert result.status == FAIL
        assert "whisper-server" in result.detail

    def test_the_fake_recognizer_is_a_warning(self) -> None:
        assert check_stt({}, set()).status == WARN


class TestTheRest:
    def test_voice_off_is_a_warning_not_a_failure(self) -> None:
        # Hints still work by hand; it is a choice, not a breakage.
        assert check_vad({"backend": "off"}).status == WARN

    def test_an_unknown_voice_backend_fails(self) -> None:
        assert check_vad({"backend": "telepathy"}).status == FAIL

    def test_the_fixture_profiles_load_with_their_languages(self) -> None:
        result, languages = check_profiles(FIXTURES)
        assert result.status == OK
        assert languages == {"en", "es"}

    def test_a_missing_profile_directory_is_a_warning(self, tmp_path: Path) -> None:
        result, _ = check_profiles(tmp_path / "nope")
        assert result.status == WARN

    def test_an_unreadable_profile_fails(self, tmp_path: Path) -> None:
        (tmp_path / "broken.json").write_text("{not json", encoding="utf-8")
        result, _ = check_profiles(tmp_path)
        assert result.status == FAIL
        assert "broken" in result.detail

    def test_a_public_bind_without_the_flag_fails(self) -> None:
        settings = {"host": "0.0.0.0", "port": 1, "token": "t"}
        assert check_server(settings, allow_public_bind=False)[0].status == FAIL

    def test_no_token_is_a_warning(self) -> None:
        settings = {"host": "10.0.0.2", "port": 1, "token": ""}
        statuses = {r.name: r.status for r in check_server(settings, False)}
        assert statuses == {"bind": OK, "token": WARN}


class TestTheReport:
    def test_any_failure_is_a_non_zero_exit(self) -> None:
        out = io.StringIO()
        assert report([Result(OK, "a", ""), Result(FAIL, "b", "why")], out) == 1
        assert "why" in out.getvalue()

    def test_warnings_alone_pass(self) -> None:
        assert report([Result(WARN, "a", "")], io.StringIO()) == 0

    def test_a_separate_assistant_is_checked_on_its_own(self) -> None:
        asked: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            asked.append(request.url.host)
            return httpx.Response(200, json=completion("ready"))

        config = {
            "llm": OPENAI,
            "assistant": {"base_url": "http://questions:8082"},
            "vad": {"backend": "off"},
        }
        settings = {"host": "127.0.0.1", "port": 1, "token": "t", "profiles": FIXTURES}
        results = run_checks(config, settings, transport=httpx.MockTransport(handler))
        by_name = {r.name: r for r in results}
        assert by_name["questions"].status == OK
        assert "questions:8082" in by_name["questions"].detail
        assert {"llm", "questions"} <= set(asked)

    @pytest.mark.parametrize("record", [False, True])
    def test_the_check_runs_from_the_command_line(
        self, record: bool, tmp_path: Path, capsys
    ) -> None:
        # Fakes everywhere: nothing to reach, so only warnings.
        config = tmp_path / "core.toml"
        config.write_text(
            f'[server]\ntoken = "t"\nprofiles = "{FIXTURES}"\n'
            f'[vad]\nbackend = "off"\n[session]\nrecord = {str(record).lower()}\n',
            encoding="utf-8",
        )
        assert main(["--config", str(config), "--check"]) == 0
        out = capsys.readouterr().out
        assert "hints" in out and "speech" in out
        assert ("on, into" in out) is record
