"""Hint generation against an OpenAI-compatible server.

This is the backend that will actually be used: ``llama.cpp``'s server, Ollama
and vLLM all speak this API, so one client covers every runtime worth
benchmarking in M0 and the choice between them stays a configuration change.

The important part is not the HTTP. It is that the prompt is built
**append-only**, so the server's prefix cache can be reused:

* The system message depends on the session's language and its preamble, and on
  nothing else: not the mode, which a manual hint may change per request. It is
  built once at ``prefill`` and never rebuilt, so what ``prefill`` sends is
  exactly the start of what every hint sends.
* Each hint appends the transcript, then the mode's instruction, after it.
* Nothing before the append point is ever rewritten.

``prefill`` sends the preamble with ``max_tokens=0``. That processes the static
context and populates the server's cache without generating anything, so the
first real hint of a session pays only for its own delta. A server that does not
support a zero-token completion simply returns nothing useful, which is
harmless: the cost moves to the first hint instead of being paid up front.

A prefill that *fails* is a different matter, and it is raised rather than
logged. It is the first time anything talks to the model server, so it is the
earliest moment a dead one can be noticed -- which is at the start of a session
rather than in the middle of a call.
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

import httpx

from core.llm.base import AskContext, HintContext, SummaryRequest
from core.protocol import Language

log = logging.getLogger("susurro.llm")

#: Short, because the machine cannot write long answers fast enough for them to
#: be read in a live conversation. See docs/architecture/inference.md.
MAX_TOKENS: dict[str, int] = {
    "conversational": 60,
    "technical": 220,
    "business": 80,
}

#: The system message's own text: language only. Everything that differs by mode
#: lives in ``SYSTEM_PROMPTS`` and goes after the transcript, so that a hint in
#: a different mode does not change the cached prefix.
BASE_PROMPTS: dict[str, str] = {
    "en": (
        "You help someone during a live conversation. The transcript labels "
        "each line 'them' (the other party) or 'me' (the person reading you). "
        "They read you while making eye contact with someone else, so be brief. "
        "The instruction after the transcript says what kind of answer is wanted."
    ),
    "es": (
        "Ayudas a alguien durante una conversación en vivo. La transcripción "
        "marca cada línea como 'them' (la otra parte) o 'me' (quien te lee). "
        "Te leen mientras miran a los ojos a otra persona, así que sé breve. "
        "La instrucción tras la transcripción dice qué tipo de respuesta se "
        "quiere."
    ),
}

#: Per mode: appended after the transcript on every hint.
SYSTEM_PROMPTS: dict[tuple[str, str], str] = {
    ("en", "conversational"): (
        "You help someone during a live conversation. Reply with at most four "
        "fragments, each on its own line starting with '- '. Keywords, not "
        "sentences. No preamble, no explanation. They are reading you while "
        "making eye contact with someone else."
    ),
    ("en", "technical"): (
        "You help someone during a live technical interview. Give the approach "
        "in one line, then a short code sketch. No preamble. Name the edge "
        "cases in a final line starting with 'Edge:'."
    ),
    ("en", "business"): (
        "You help someone during a live business meeting. 'them' is the other "
        "party and 'me' is the person reading you. Answer FIRST what 'them' said "
        "last: what to say now, in keywords. At most four lines starting with "
        "'- ', each under 10 words. Do not repeat what 'me' already said. No "
        "preamble, no pleasantries."
    ),
    ("es", "conversational"): (
        "Ayudas a alguien durante una conversación en vivo. Responde con cuatro "
        "fragmentos como máximo, cada uno en su línea empezando por '- '. "
        "Palabras clave, no frases. Sin preámbulo. Te leen mientras miran a los "
        "ojos a otra persona."
    ),
    ("es", "technical"): (
        "Ayudas a alguien durante una entrevista técnica en vivo. Da el enfoque "
        "en una línea y luego un esbozo de código. Sin preámbulo. Nombra los "
        "casos límite en una línea final que empiece por 'Límites:'."
    ),
    ("es", "business"): (
        "Ayudas a alguien durante una reunión de negocio en vivo. 'them' es la "
        "otra parte y 'me' es quien te lee. Responde PRIMERO a lo último que "
        "dijo 'them': qué decir ahora, en palabras clave. Como máximo cuatro "
        "líneas que empiecen por '- ', de menos de 10 palabras cada una. No "
        "repitas lo que 'me' ya dijo. Sin preámbulo ni cortesías."
    ),
}

#: Appended after the transcript, every time. The system prompt and the profile
#: come first and are long; a small model given a transcript with nothing after
#: it answers the profile -- its notes, its goal -- rather than the last thing
#: said. On the six questions of a recorded call, the hint talked about the
#: scheduled site visit in 11 of 15 answers where it had nothing to do with the
#: question. With this line it did in 5; with this line and the revised business
#: prompt, in 1, and no hint was cut off mid-sentence (it had been 18 of 18).
#: It sits at the very end, so the transcript before it stays an unchanged prefix.
#:
#: Only the business mode has been measured. In the technical mode the same line
#: made the model answer in the first person ("I would implement...") instead of
#: giving the approach in one line, so it is not applied there until someone
#: has measured what it does.
LAST_THING_MODES = frozenset({"business"})
LAST_THING: dict[str, str] = {
    "en": "[Respond to the last thing 'them' said.]",
    "es": "[Responde a lo último que dijo 'them'.]",
}


#: A typed question gets longer than a hint: it is read on purpose, not in a
#: glance. Still bounded, because at the decode rates of a small machine 300
#: tokens is already many seconds.
ANSWER_MAX_TOKENS = 300
#: A note covers ~4000 characters of speech. Measured notes were 700-1100
#: characters (~170-260 tokens); at 250 two of five were cut mid-sentence and
#: every merge was, and a cut note loses whatever it was about to say. The
#: instruction's line limit is what keeps notes short, not this.
SUMMARY_MAX_TOKENS = 320
SUMMARY_TEMPERATURE = 0.1

#: The headings and instructions of a question and of a summary. Like the
#: hint instructions, they go after the transcript so that the system message
#: -- the prefilled part -- is shared with hints.
ASK_TEXT: dict[str, dict[str, str]] = {
    "en": {
        "notes": "Notes on the earlier part of the conversation:",
        "omitted": "[Part of the conversation between the notes and the transcript is missing.]",
        "transcript": "Transcript since then:",
        "exchanges": "Earlier questions and answers:",
        "instruction": (
            "Answer the question below about this conversation, for the person "
            "labelled 'me'. Use only what the notes and the transcript say; if "
            "they do not say it, answer that it was not mentioned. Quote figures, "
            "names and dates exactly. A few short lines, no preamble."
        ),
        "question": "Question:",
    },
    "es": {
        "notes": "Notas de la parte anterior de la conversación:",
        "omitted": "[Falta una parte de la conversación entre las notas y la transcripción.]",
        "transcript": "Transcripción desde entonces:",
        "exchanges": "Preguntas y respuestas anteriores:",
        "instruction": (
            "Responde a la pregunta de abajo sobre esta conversación, para la "
            "persona marcada como 'me'. Usa solo lo que dicen las notas y la "
            "transcripción; si no lo dicen, responde que no se mencionó. Cita "
            "cifras, nombres y fechas exactamente. Pocas líneas cortas, sin "
            "preámbulo."
        ),
        "question": "Pregunta:",
    },
}

SUMMARY_TEXT: dict[str, dict[str, str]] = {
    "en": {
        "excerpt": "Transcript excerpt:",
        "block": (
            "Write notes on the transcript excerpt above, for answering "
            "questions about it later. Keep facts, figures, names, dates, "
            "decisions, commitments and open questions, and who said each "
            "('them' or 'me'). Add nothing that was not said. At most 8 lines "
            "starting with '- '."
        ),
        "notes": "Notes:",
        "merge": (
            "Merge the notes above into one set of notes. Keep every figure, "
            "name, date, decision, commitment and open question, and who said "
            "it; drop only repetition. At most 8 lines starting with '- '."
        ),
    },
    "es": {
        "excerpt": "Fragmento de la transcripción:",
        "block": (
            "Escribe notas sobre el fragmento de arriba, para responder después "
            "preguntas sobre él. Conserva hechos, cifras, nombres, fechas, "
            "decisiones, compromisos y preguntas abiertas, y quién dijo cada "
            "cosa ('them' o 'me'). No añadas nada que no se dijera. Como máximo "
            "8 líneas que empiecen por '- '."
        ),
        "notes": "Notas:",
        "merge": (
            "Funde las notas de arriba en un solo conjunto. Conserva toda cifra, "
            "nombre, fecha, decisión, compromiso y pregunta abierta, y quién lo "
            "dijo; quita solo lo repetido. Como máximo 8 líneas que empiecen "
            "por '- '."
        ),
    },
}


def ask_body(context: AskContext) -> str:
    """The user message of a question. Order: notes, transcript, exchanges, ask.

    Notes only ever grow at their end and the transcript only at its end, so
    between two compactions consecutive questions share everything up to the
    last line spoken.
    """
    text = ASK_TEXT.get(context.language, ASK_TEXT["en"])
    parts: list[str] = []
    if context.notes:
        parts.append(text["notes"] + "\n" + "\n".join(context.notes))
    if context.omitted:
        parts.append(text["omitted"])
    transcript = "\n".join(context.transcript) if context.transcript else "(no speech yet)"
    parts.append(text["transcript"] + "\n" + transcript)
    if context.exchanges:
        lines = []
        for question, answer in context.exchanges:
            lines.append(f"Q: {question}\nA: {answer.strip()}")
        parts.append(text["exchanges"] + "\n" + "\n".join(lines))
    parts.append(text["instruction"] + "\n" + text["question"] + " " + context.question)
    return "\n\n".join(parts)


def summary_body(request: SummaryRequest) -> str:
    text = SUMMARY_TEXT.get(request.language, SUMMARY_TEXT["en"])
    if request.kind == "merge":
        return text["notes"] + "\n" + "\n\n".join(request.notes) + "\n\n" + text["merge"]
    parts = []
    parts.append(text["excerpt"] + "\n" + "\n".join(request.lines))
    parts.append(text["block"])
    return "\n\n".join(parts)


def system_prompt(language: str, mode: str) -> str:
    """The mode's instruction, which goes after the transcript."""
    return SYSTEM_PROMPTS.get(
        (language, mode), SYSTEM_PROMPTS[("en", "conversational")]
    )


def system_message(language: str, preamble: str) -> dict:
    """The first message of every request, prefill and hint alike."""
    base = BASE_PROMPTS.get(language, BASE_PROMPTS["en"])
    content = f"{base}\n\n{preamble}" if preamble else base
    return {"role": "system", "content": content}


@dataclass
class OpenAICompatGenerator:
    """Streaming chat-completions client.

    Works against any server exposing ``POST /v1/chat/completions`` with
    ``stream: true`` — llama.cpp, Ollama, vLLM, LM Studio.
    """

    base_url: str = "http://127.0.0.1:8080"
    model: str = "local"
    api_key: str = ""
    timeout_s: float = 60.0
    temperature: float = 0.3

    preamble: str = field(default="", init=False)
    prefill_count: int = field(default=0, init=False)
    _client: httpx.AsyncClient | None = field(default=None, init=False)

    def client(self) -> httpx.AsyncClient:
        if self._client is None:
            headers = {"Content-Type": "application/json"}
            if self.api_key:
                headers["Authorization"] = f"Bearer {self.api_key}"
            # A new connection per request. With connections reused,
            # llama-server (through an ssh tunnel to the reference Mac) now and
            # then answered a request with a closed socket: 2 failures in 260
            # sequential requests, "Server disconnected without sending a
            # response", against 0 in 300 without reuse (2026-11-19). Each
            # such failure is a lost hint. The connection costs nothing that
            # showed up next to the model's own time.
            self._client = httpx.AsyncClient(
                base_url=self.base_url.rstrip("/"),
                headers=headers,
                timeout=self.timeout_s,
                limits=httpx.Limits(max_keepalive_connections=0),
            )
        return self._client

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    def messages(self, context: HintContext, preamble: str) -> list[dict]:
        """Build a hint request. Order is the contract, not a style choice.

        System message first and unchanged for the whole session, then the
        transcript, then the mode's instruction. Anything that reordered these
        would move the cache boundary and cost a full prefill. The next hint's
        transcript replaces the suffix after the old one's end, which is the
        only part that was ever going to change.
        """
        language, mode = context.language, context.mode
        body = "\n".join(context.transcript) if context.transcript else "(no speech yet)"
        body += "\n\n" + system_prompt(language, mode)
        if context.transcript and mode in LAST_THING_MODES:
            body += "\n" + LAST_THING.get(language, LAST_THING["en"])
        return [system_message(language, preamble), {"role": "user", "content": body}]

    async def prefill(self, preamble: str, language: Language) -> None:
        self.preamble = preamble
        self.prefill_count += 1
        payload = {
            "model": self.model,
            "messages": [system_message(language, preamble)],
            "max_tokens": 0,
            "stream": False,
        }
        # Failures are raised rather than swallowed. Whether a dead model
        # server should stop a session is the server's decision, not this
        # backend's -- and swallowing it here meant a session started happily
        # with nothing behind it and the user found out mid-call.
        response = await self.client().post("/v1/chat/completions", json=payload)
        response.raise_for_status()

    async def stream(self, context: HintContext) -> AsyncIterator[str]:
        payload = {
            "model": self.model,
            "messages": self.messages(context, self.preamble),
            "max_tokens": MAX_TOKENS.get(context.mode, 80),
            "temperature": self.temperature,
        }
        async for chunk in self._stream(payload):
            yield chunk

    async def answer(self, context: AskContext) -> AsyncIterator[str]:
        payload = {
            "model": self.model,
            "messages": [
                system_message(context.language, self.preamble),
                {"role": "user", "content": ask_body(context)},
            ],
            "max_tokens": ANSWER_MAX_TOKENS,
            "temperature": self.temperature,
        }
        async for chunk in self._stream(payload):
            yield chunk

    async def summarize(self, request: SummaryRequest) -> AsyncIterator[str]:
        # The same system message as a hint, preamble included: it is already
        # in the server's cache, and it tells the summarizer who the people
        # and the terms are.
        payload = {
            "model": self.model,
            "messages": [
                system_message(request.language, self.preamble),
                {"role": "user", "content": summary_body(request)},
            ],
            "max_tokens": SUMMARY_MAX_TOKENS,
            "temperature": SUMMARY_TEMPERATURE,
        }
        async for chunk in self._stream(payload):
            yield chunk

    async def _stream(self, payload: dict) -> AsyncIterator[str]:
        async with self.client().stream(
            "POST", "/v1/chat/completions", json={**payload, "stream": True}
        ) as response:
            response.raise_for_status()
            async for line in response.aiter_lines():
                chunk = parse_sse_chunk(line)
                if chunk:
                    yield chunk


def parse_sse_chunk(line: str) -> str | None:
    """Pull the text out of one server-sent-events line.

    Tolerant on purpose: servers differ on keep-alive comments, blank lines and
    whether the final ``[DONE]`` arrives at all, and none of that is worth
    failing a live hint over.
    """
    line = line.strip()
    if not line or line.startswith(":") or not line.startswith("data:"):
        return None
    data = line[len("data:") :].strip()
    if data == "[DONE]":
        return None
    try:
        payload = json.loads(data)
    except json.JSONDecodeError:
        log.debug("unparseable SSE line: %r", line[:120])
        return None
    choices = payload.get("choices") or []
    if not choices:
        return None
    delta = choices[0].get("delta") or {}
    content = delta.get("content")
    return content or None
