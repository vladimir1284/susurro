"""Command line entry point for the core.

Backends are chosen by configuration, not by import. That is what lets the same
server run against fakes on a laptop with no models and against real ones on the
machine that has them.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import secrets
import sys
from pathlib import Path
from typing import Any

from core.bleed import BleedGate
from core.devices import DeviceManager, default_remember_path, pulse_available
from core.devices_mac import mac_available, mac_source, read_mac_inventory
from core.llm.base import Assistant, HintGenerator
from core.server import CONSOLE_ROOT, DEFAULT_PORT, Core, load_config, run
from core.session import memory
from core.session.history import HistoryStore
from core.session.memory import ConversationMemory
from core.session.profiles import ProfileStore
from core.stt.base import Recognizer
from core.vad import Detector, build_detector

log = logging.getLogger("susurro.core")

DEFAULT_PROFILES = Path("profiles")


def build_recognizer(config: dict[str, Any]) -> Recognizer:
    kind = config.get("backend", "fake")
    if kind == "fake":
        from core.stt.fake import ScriptedRecognizer, ScriptedUtterance

        script = [
            ScriptedUtterance(lane=item["lane"], text=item["text"],
                              frames=item.get("frames", 25))
            for item in config.get("script", [])
        ]
        return ScriptedRecognizer(script=script, language=config.get("language", "en"))
    if kind == "whisper":
        from core.stt.whisper import WhisperRecognizer

        return WhisperRecognizer(
            language=config.get("language", "en"),
            model_size=config.get("model"),
            device=config.get("device", "auto"),
            compute_type=config.get("compute_type", "int8"),
        )
    if kind == "whispercpp":
        from core.stt.whispercpp import WhisperCppRecognizer

        return WhisperCppRecognizer(
            language=config.get("language", "en"),
            base_url=config.get("base_url", "http://127.0.0.1:8081"),
        )
    raise SystemExit(
        f"unknown stt backend {kind!r}: expected 'fake', 'whisper' or 'whispercpp'"
    )


def build_generator(config: dict[str, Any]) -> HintGenerator:
    kind = config.get("backend", "fake")
    if kind == "fake":
        from core.llm.fake import CannedHintGenerator

        return CannedHintGenerator(chunk_delay_s=config.get("chunk_delay_s", 0.05))
    if kind == "openai":
        from core.llm.openai_compat import OpenAICompatGenerator

        return OpenAICompatGenerator(
            base_url=config.get("base_url", "http://127.0.0.1:8080"),
            model=config.get("model", "local"),
            api_key=config.get("api_key", ""),
            temperature=config.get("temperature", 0.3),
        )
    raise SystemExit(f"unknown llm backend {kind!r}: expected 'fake' or 'openai'")


#: The connection settings an ``[assistant]`` section may override. Everything
#: else in ``[llm]`` (the hint window, the memory sizes) is not about which
#: model answers.
ASSISTANT_KEYS = ("backend", "base_url", "model", "api_key", "temperature", "chunk_delay_s")


def assistant_config(config: dict[str, Any]) -> dict[str, Any] | None:
    """The model settings for typed questions and their notes, or ``None``.

    ``None`` -- no ``[assistant]`` section -- means the hint model does both,
    which is the tested arrangement: one model server, one cache slot, one
    prefilled preamble shared by hints, questions and summaries. A section
    starts from ``[llm]`` and overrides what it names, so pointing questions at
    a second server is one line.
    """
    section = config.get("assistant")
    if not section:
        return None
    llm = config.get("llm", {})
    merged = {key: llm[key] for key in ASSISTANT_KEYS if key in llm}
    merged.update(section)
    return merged


def build_assistant(config: dict[str, Any]) -> Assistant | None:
    settings = assistant_config(config)
    if settings is None:
        return None
    generator = build_generator(settings)
    if not isinstance(generator, Assistant):
        raise SystemExit(f"the [assistant] backend {settings.get('backend')!r} cannot answer")
    return generator


def build_devices(section: dict[str, Any], core: Core) -> DeviceManager | None:
    """The core captures this machine's devices unless told not to.

    On by default where a PulseAudio-compatible server answers, or on macOS
    once ``susurro-mac-audio`` is built: picking the
    microphone and seeing its level in the console is what stops the failures
    of 2026-11-23 (a dead lane nobody noticed, a microphone of exact zeros).
    Nothing is opened until a console asks, or ``mic``/``far`` name a source.
    """
    if not section.get("local", True):
        return None
    backend: dict[str, Any] = {}
    if not pulse_available():
        if sys.platform == "darwin" and mac_available():
            backend = {"open_source": mac_source, "inventory_reader": read_mac_inventory}
        elif sys.platform == "darwin":
            log.info(
                "susurro-mac-audio not built (tools/macos/build.sh): "
                "lanes come from susurro-capture only"
            )
            return None
        else:
            log.info("no PulseAudio-compatible server: lanes come from susurro-capture only")
            return None
    initial = {lane: section.get(lane) or None for lane in ("mic", "far")}
    for lane, choice in initial.items():
        if choice == "auto" and lane != "far":
            raise SystemExit("[capture] mic cannot be \"auto\"; name a source")
    remember = section.get("remember", True)
    if remember is True:
        remember_path: Path | None = default_remember_path()
    elif remember is False:
        remember_path = None
    else:
        remember_path = Path(str(remember)).expanduser()
    return DeviceManager(
        sink=core, publish=core.broadcast, initial=initial, remember=remember_path,
        **backend,
    )


def build_memory(config: dict[str, Any]) -> ConversationMemory:
    """What questions remember of a long call. Every size is an estimate."""
    return ConversationMemory(
        compact_chars=int(config.get("memory_compact_chars", memory.COMPACT_CHARS)),
        block_chars=int(config.get("memory_block_chars", memory.BLOCK_CHARS)),
        notes_chars=int(config.get("memory_notes_chars", memory.NOTES_CHARS)),
        literal_cap_chars=int(
            config.get("memory_literal_cap_chars", memory.LITERAL_CAP_CHARS)
        ),
    )


def build_detectors(config: dict[str, Any]) -> dict[str, Detector] | None:
    """One detector per lane, or None when end-of-turn detection is off.

    Detectors carry state across windows, so the lanes cannot share one.
    """
    far = build_detector(config)
    if far is None:
        return None
    return {"far": far, "mic": build_detector(config)}


def build_bleed(config: dict[str, Any]) -> BleedGate:
    """The loudspeaker rule for the mic lane. ``bleed_ratio = 0`` starts it off.

    Built even when off, so the console can turn it on mid-call and the
    configured far floor still applies.
    """
    ratio = float(config.get("bleed_ratio", BleedGate.ratio))
    floor = float(config.get("bleed_far_floor", BleedGate.far_floor))
    return BleedGate(ratio=ratio, far_floor=floor)


def build_history(config: dict[str, Any]) -> HistoryStore:
    """Recorded sessions. Off unless asked for.

    The project's argument is that a conversation stays on machines you own.
    Writing every meeting to disk by default would undercut it, so this
    defaults to disabled and the console shows when it is not. The console
    may choose per session (off, transcript, or transcript and audio) unless
    ``record_from_console`` is false; nothing it chooses outlives the session.
    """
    return HistoryStore(
        directory=Path(config.get("directory", "sessions")),
        enabled=bool(config.get("record", False)),
        audio=bool(config.get("record_audio", False)),
        from_console=bool(config.get("record_from_console", True)),
    )


def audio_min_free_bytes(config: dict[str, Any]) -> int:
    """``[session] audio_min_free_mb`` in bytes: audio stops below it."""
    return max(0, int(config.get("audio_min_free_mb", 1024))) * 1_000_000


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="susurro-core",
        description="Run the Susurro core: speech recognition, hints, and the console.",
    )
    parser.add_argument("--config", type=Path, help="TOML configuration file")
    parser.add_argument("--host", help="interface to bind (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, help=f"port (default: {DEFAULT_PORT})")
    parser.add_argument("--token", help="shared token; generated if absent")
    parser.add_argument("--profiles", type=Path, help="directory of profile JSON files")
    parser.add_argument(
        "--console-dir",
        type=Path,
        help="serve this directory as the console instead of the bundled one "
        "(for trying the new console, built to console-next/, before it replaces "
        "the bundled one)",
    )
    parser.add_argument(
        "--allow-public-bind",
        action="store_true",
        help="permit binding 0.0.0.0; refused otherwise",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="check that every model server and dependency the configuration "
        "names is there, then exit (non-zero if something is missing)",
    )
    parser.add_argument("-v", "--verbose", action="store_true")
    return parser


def resolve(args: argparse.Namespace, config: dict[str, Any]) -> dict[str, Any]:
    server = config.get("server", {})
    return {
        "host": args.host or server.get("host", "127.0.0.1"),
        "port": args.port or server.get("port", DEFAULT_PORT),
        "token": args.token or server.get("token", ""),
        "profiles": args.profiles or Path(server.get("profiles", DEFAULT_PROFILES)),
        "console": args.console_dir or CONSOLE_ROOT,
    }


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(name)s %(message)s",
    )

    config = load_config(args.config)
    settings = resolve(args, config)

    if args.check:
        from core.check import report, run_checks

        # One line per check is the report; a request log under each is noise.
        logging.getLogger("httpx").setLevel(logging.WARNING)
        results = run_checks(config, settings, allow_public_bind=args.allow_public_bind)
        return report(results)

    if settings["host"] in ("0.0.0.0", "::") and not args.allow_public_bind:
        print(
            "refusing to bind "
            f"{settings['host']}: the core answers on a shared token in a query "
            "parameter, which is not an authentication scheme to expose to a "
            "network you do not control. Pass --allow-public-bind if you meant it.",
            file=sys.stderr,
        )
        return 2

    token = settings["token"] or secrets.token_urlsafe(16)
    if not settings["token"]:
        log.warning("no token configured; generated one for this run")

    core = Core(
        profiles=ProfileStore(settings["profiles"]),
        recognizer=build_recognizer(config.get("stt", {})),
        generator=build_generator(config.get("llm", {})),
        assistant=build_assistant(config),
        token=token,
        detectors=build_detectors(config.get("vad", {})),
        bleed=build_bleed(config.get("vad", {})),
        history=build_history(config.get("session", {})),
        audio_min_free_bytes=audio_min_free_bytes(config.get("session", {})),
        memory=build_memory(config.get("llm", {})),
        context_tokens=int(config.get("llm", {}).get("context_tokens", 0)),
        transcript_budget_chars=int(
            config.get("llm", {}).get("transcript_budget_chars", 12000)
        ),
        speculate_min_words=int(config.get("vad", {}).get("speculate_min_words", 0)),
        speculate_min_turn_s=float(config.get("vad", {}).get("speculate_min_turn_s", 0.0)),
        speculate_skip_while_user_speaks=bool(
            config.get("vad", {}).get("speculate_skip_while_user_speaks", False)
        ),
    )

    core.devices = build_devices(config.get("capture", {}), core)

    url = f"http://{settings['host']}:{settings['port']}/?token={token}"
    # Flushed: when stdout is a file or a pipe these lines otherwise sit in the
    # buffer until the core exits, and the console URL is the one line needed.
    print(f"console: {url}", flush=True)
    print(f"profiles: {settings['profiles']} {core.profiles.list_ids()}", flush=True)
    try:
        asyncio.run(run(core, settings["host"], settings["port"], settings["console"]))
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
