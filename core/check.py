"""``susurro-core --check``: is everything the configuration names actually there?

The core starts happily against a model server that is not running, and finds
out when a session starts -- or, worse, in the middle of a call. Every way it
has failed on a real machine so far had a cheap test that could have been run
before the call instead:

* ``libopus`` missing, so the core died on import with a ``ctypes`` error.
* The model server down, or the ssh tunnel to it closed.
* ``llama-server`` left with reasoning on. The model then spends every token
  thinking, ``content`` stays empty, and 108 hints in a row "completed" with no
  text (2026-11-18). Nothing in the server's own log says so.
* Silero not installed, so end-of-turn quietly fell back to a loudness
  threshold.

Each check returns one line. ``fail`` means a session would not work as
configured; ``warn`` means it would work, differently from what was probably
meant. Every check talks to the real thing -- a real decode, a real completion
-- because reaching a port proves only that something is listening on it.
"""

from __future__ import annotations

import io
import time
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

OK, WARN, FAIL = "ok", "warn", "FAIL"

#: A cold model can take a while to answer its first request after loading.
PROBE_TIMEOUT_S = 60.0


@dataclass(frozen=True, slots=True)
class Result:
    status: str
    name: str
    detail: str


def check_opus() -> Result:
    try:
        import opuslib  # noqa: F401
    except Exception as exc:  # noqa: BLE001 - ctypes raises several kinds
        return Result(
            FAIL,
            "opus",
            f"{exc}. Install the system library: `sudo apt-get install libopus0` "
            "(Debian/Ubuntu) or `brew install opus` (macOS)",
        )
    return Result(OK, "opus", "libopus loads")


def check_server(settings: dict[str, Any], allow_public_bind: bool) -> list[Result]:
    out = []
    host = settings["host"]
    if host in ("0.0.0.0", "::") and not allow_public_bind:
        out.append(Result(FAIL, "bind", f"{host} is refused without --allow-public-bind"))
    elif host in ("127.0.0.1", "localhost", "::1"):
        out.append(
            Result(
                WARN,
                "bind",
                f"{host}: only this machine can open the console or connect a "
                "capture client. Set [server] host to this machine's LAN address "
                "to use a phone",
            )
        )
    else:
        out.append(Result(OK, "bind", f"{host}:{settings['port']}"))
    if settings["token"]:
        out.append(Result(OK, "token", "set"))
    else:
        out.append(
            Result(WARN, "token", "unset: a new one each run, so a bookmarked console URL breaks")
        )
    return out


def check_profiles(directory: Path) -> tuple[Result, set[str]]:
    """The profiles, and the languages they are in."""
    from core.session.profiles import ProfileError, ProfileStore

    if not directory.is_dir():
        return (
            Result(WARN, "profiles", f"{directory} does not exist; create one in the console (New)"),
            set(),
        )
    store = ProfileStore(directory)
    languages: set[str] = set()
    broken: list[str] = []
    ids = store.list_ids()
    for profile_id in ids:
        try:
            languages.add(store.load(profile_id).language)
        except ProfileError as exc:
            broken.append(f"{profile_id} ({exc})")
    if broken:
        return Result(FAIL, "profiles", "unreadable: " + "; ".join(broken)), languages
    if not ids:
        return Result(WARN, "profiles", f"none in {directory}; create one in the console (New)"), languages
    return Result(OK, "profiles", f"{len(ids)} in {directory}: {', '.join(ids)}"), languages


def silence_wav(seconds: float = 0.5) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(16000)
        wav.writeframes(b"\x00\x00" * int(16000 * seconds))
    return out.getvalue()


def check_stt(
    config: dict[str, Any],
    languages: set[str],
    transport: httpx.BaseTransport | None = None,
) -> Result:
    backend = config.get("backend", "fake")
    if backend == "fake":
        return Result(WARN, "speech", "backend 'fake': replays a script, transcribes nothing")
    if backend == "whispercpp":
        url = config.get("base_url", "http://127.0.0.1:8081")
        try:
            with httpx.Client(base_url=url, timeout=PROBE_TIMEOUT_S, transport=transport) as client:
                started = time.monotonic()
                response = client.post(
                    "/inference",
                    files={"file": ("check.wav", silence_wav(), "audio/wav")},
                    data={"response_format": "verbose_json", "temperature": "0.0"},
                )
                response.raise_for_status()
                body = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            return Result(
                FAIL,
                "speech",
                f"whisper.cpp at {url}: {exc}. Is whisper-server running, and the "
                "tunnel to it open?",
            )
        if not isinstance(body, dict) or ("segments" not in body and "text" not in body):
            return Result(FAIL, "speech", f"{url} answered, but not like whisper-server does")
        elapsed = time.monotonic() - started
        return Result(OK, "speech", f"whisper.cpp at {url} decoded 0.5 s in {elapsed:.2f} s")
    if backend == "whisper":
        try:
            from faster_whisper.utils import download_model
        except ImportError:
            return Result(
                FAIL, "speech", "faster-whisper is not installed: pip install -e '.[whisper]'"
            )
        from core.stt.whisper import DEFAULT_MODELS

        # Unset, the model follows each profile's language.
        if config.get("model"):
            wanted = [config["model"]]
        else:
            langs = languages or {config.get("language", "en")}
            wanted = sorted({DEFAULT_MODELS.get(lang, "small") for lang in langs})
        missing = []
        for name in wanted:
            try:
                download_model(name, local_files_only=True)
            except Exception:  # noqa: BLE001 - not cached, whatever the library calls it
                missing.append(name)
        if missing:
            return Result(
                WARN,
                "speech",
                f"faster-whisper weights not cached: {', '.join(missing)}. They "
                "download the first time a session starts, which takes minutes",
            )
        return Result(OK, "speech", f"faster-whisper, cached: {', '.join(wanted)}")
    return Result(FAIL, "speech", f"unknown backend {backend!r}")


def check_vad(config: dict[str, Any]) -> Result:
    backend = config.get("backend", "silero")
    if backend == "off":
        return Result(WARN, "voice", "off: hints only start when asked for (Space)")
    if backend == "energy":
        return Result(WARN, "voice", "energy threshold: cannot tell a voice from a door")
    if backend == "silero":
        from core.vad import _load_silero

        try:
            _load_silero(None)
        except (FileNotFoundError, ImportError) as exc:
            return Result(
                WARN, "voice", f"silero unavailable, the core will fall back to energy: {exc}"
            )
        return Result(OK, "voice", "silero loads")
    return Result(FAIL, "voice", f"unknown backend {backend!r}")


def check_llm(
    name: str,
    config: dict[str, Any],
    transport: httpx.BaseTransport | None = None,
) -> Result:
    """One short completion, the way a hint asks for it, and what came back."""
    backend = config.get("backend", "fake")
    if backend == "fake":
        return Result(WARN, name, "backend 'fake': canned text, no model")
    if backend != "openai":
        return Result(FAIL, name, f"unknown backend {backend!r}")
    url = config.get("base_url", "http://127.0.0.1:8080").rstrip("/")
    headers = {}
    if config.get("api_key"):
        headers["Authorization"] = f"Bearer {config['api_key']}"
    payload = {
        "model": config.get("model", "local"),
        "messages": [{"role": "user", "content": "Reply with the single word: ready"}],
        "max_tokens": 16,
        "temperature": 0.0,
        "stream": False,
    }
    try:
        with httpx.Client(
            base_url=url, timeout=PROBE_TIMEOUT_S, headers=headers, transport=transport
        ) as client:
            served = served_model(client)
            started = time.monotonic()
            response = client.post("/v1/chat/completions", json=payload)
            response.raise_for_status()
            body = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        return Result(
            FAIL, name, f"{url}: {exc}. Is the model server running, and the tunnel to it open?"
        )
    elapsed = time.monotonic() - started
    message = ((body.get("choices") or [{}])[0].get("message")) or {}
    content = (message.get("content") or "").strip()
    reasoning = (message.get("reasoning_content") or "").strip()
    if (not content and reasoning) or content.startswith("<think>"):
        return Result(
            FAIL,
            name,
            f"{url} ({served}) spends its tokens thinking before it answers, so "
            "every hint would come back empty. Start llama-server with "
            "`--reasoning off` (or turn thinking off in whatever serves it)",
        )
    if not content:
        return Result(FAIL, name, f"{url} ({served}) answered with no text")
    return Result(OK, name, f"{url} ({served}) answered {content[:24]!r} in {elapsed:.2f} s")


def served_model(client: httpx.Client) -> str:
    """The model the server says it has loaded, for the report. Best effort:
    not every server lists one, and a wrong name here costs nothing."""
    try:
        response = client.get("/v1/models")
        response.raise_for_status()
        data = response.json().get("data") or []
        if data and data[0].get("id"):
            return str(data[0]["id"])
    except (httpx.HTTPError, ValueError, AttributeError):
        pass
    return "model unknown"


def run_checks(
    config: dict[str, Any],
    settings: dict[str, Any],
    allow_public_bind: bool = False,
    transport: httpx.BaseTransport | None = None,
) -> list[Result]:
    from core.factory import assistant_config

    results = [check_opus(), *check_server(settings, allow_public_bind)]
    profiles, languages = check_profiles(Path(settings["profiles"]))
    results.append(profiles)
    results.append(check_stt(config.get("stt", {}), languages, transport))
    results.append(check_vad(config.get("vad", {})))
    results.append(check_llm("hints", config.get("llm", {}), transport))
    separate = assistant_config(config)
    if separate is None:
        results.append(Result(OK, "questions", "answered by the hint model"))
    else:
        results.append(check_llm("questions", separate, transport))
    recording = config.get("session", {}).get("record", False)
    results.append(
        Result(
            OK,
            "recording",
            f"on, into {config.get('session', {}).get('directory', 'sessions')}/"
            if recording
            else "off",
        )
    )
    return results


def report(results: list[Result], out=None) -> int:
    import sys

    out = out or sys.stdout
    for result in results:
        print(f"{result.status:>4}  {result.name:<10} {result.detail}", file=out)
    failed = [r for r in results if r.status == FAIL]
    if failed:
        print(f"\n{len(failed)} check(s) failed.", file=out)
        return 1
    return 0
