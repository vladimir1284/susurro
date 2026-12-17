"""Model backends built from configuration.

Here rather than in ``core.main`` so the server can rebuild them when the
console changes the models (``Core.reconfigure``) without importing the entry
point, which imports the server.

Constructing is cheap on purpose: no weights are loaded and no connection is
opened until a session starts, so a rebuild from the console costs nothing
until it is used.
"""

from __future__ import annotations

from typing import Any

from core.llm.base import Assistant, HintGenerator
from core.stt.base import Recognizer


class ModelsError(Exception):
    """A model configuration that cannot be built, or saved.

    At start-up the core exits with it; from the console the previous models
    stay in place and the console is told.
    """

    code = "models_failed"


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
            model_size=config.get("model") or None,
            device=config.get("device", "auto"),
            compute_type=config.get("compute_type", "int8"),
        )
    if kind == "whispercpp":
        from core.stt.whispercpp import WhisperCppRecognizer

        return WhisperCppRecognizer(
            language=config.get("language", "en"),
            base_url=config.get("base_url", "http://127.0.0.1:8081"),
        )
    raise ModelsError(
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
    raise ModelsError(f"unknown llm backend {kind!r}: expected 'fake' or 'openai'")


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
        raise ModelsError(f"the [assistant] backend {settings.get('backend')!r} cannot answer")
    return generator
