# Inference

!!! warning "Mostly estimates"
    The numbers on this page are derived from published hardware specifications and model
    sizes. [M0](../roadmap.md#m0-benchmark) has since measured part of them on the reference
    machine (time to first token, prefill, decode speed, speech speed, the effect of the
    prefix prefill; see `bench/results/2026-11-17-awake.md`). Memory with both models loaded
    (about 4.2 GB measured, far under the estimate) is measured; MLX and long calls are still estimates. If a measured number contradicts something here,
    the measurement wins and this page gets corrected.

## The binding constraint is memory

The reference core is a Mac mini M4 with **16 GB of unified memory** and roughly
**120 GB/s** of memory bandwidth. Both models have to be resident simultaneously —
unloading and reloading between a transcript segment and a hint would cost seconds.

| Component | Quantization | Memory |
|---|---|---|
| macOS and background services | — | ~3.5 GB |
| Speech model (`whisper-large-v3-turbo`) | q8 | ~1.6 GB |
| Language model, 8B class | q4 | ~5 GB |
| KV cache, 8k context | — | ~1 GB |
| **Total** | | **~11 GB** |

That leaves about 5 GB of headroom, which is the right amount: macOS gets unhappy well
before memory is literally exhausted, and the console browser plus the core process
itself need room.

A 14B model at q4 is roughly 9 GB, bringing the total to about 15 GB. That is not a
tight fit, it is a broken one. **The practical ceiling is the 8B class** — Qwen3-8B or
Llama-3.1-8B.

## Decode speed

Generation of each token requires reading the full weight set from memory. At 120 GB/s
with 5 GB of weights, the theoretical ceiling is about 24 tokens/s; real throughput on
Apple Silicon typically lands meaningfully below the bandwidth ceiling, so plan for
15–20 tokens/s.

That rate shapes the product. A 40-token hint in bullet form appears in roughly two to
three seconds of streaming, which is usable because you start reading the first bullet
while the rest arrives. A 400-token essay takes twenty seconds and is useless in a live
conversation. **Hints are short by architecture, not by preference.**

## Prompt cache is a requirement, not an optimization

Decode speed is the comfortable half of the problem. Prefill is the dangerous half.

A hint prompt contains the system instructions, your résumé, the job description or
meeting agenda, and the recent transcript — call it 2–3k tokens. Processing that from
scratch on every hint request puts seconds of latency in front of the first token, and
blows the entire budget from [Audio pipeline](audio.md#latency-budget) before the model
has said anything.

The fix is to never process it from scratch. The session preamble — system prompt plus
all static context — is prefilled **once** when the session starts, and its KV cache is
retained. Each subsequent hint only prefills the delta: the new transcript lines, on the
order of 100 tokens.

This requires the prompt to be strictly **append-only**. Anything that rewrites earlier
tokens invalidates the cache from that point forward and reintroduces the full prefill
cost. Concretely:

- Static context goes first and never changes mid-session.
- What `prefill` sends is exactly the start of what every hint sends: the system message
  depends on the session's language and its preamble, and on nothing else. The mode's
  instruction goes **after** the transcript, so a manual hint in a different mode does not
  change the cached prefix. A test checks this for every language and mode.
- Transcript lines are appended, never edited — which is why only
  `transcript.final` enters the context, never `transcript.partial`.
- Context overflow is handled by starting a new cache branch at a segment boundary, not
  by rewriting history in place. Concretely: a hint carries a window of whole transcript
  lines, at most `[llm] transcript_budget_chars` characters (default 12000, about 3k
  tokens; a conservative figure not yet tuned against M0). The window holds still while
  the transcript fits. When it does not, it jumps forward to keep about half the budget:
  one cache miss, then a long quiet stretch, rather than a shifting prompt start that
  would discard the cache on every hint. The preamble is never in the window, so there is
  nothing to re-prefill.

Both candidate runtimes support this:

| Runtime | Mechanism |
|---|---|
| `llama.cpp` server | Slots with prefix-cache reuse; `--slot-save-path` for persistence |
| `mlx-lm` | Explicit prompt cache objects, saved and restored between calls |

Both expose an OpenAI-compatible HTTP API, so Susurro reaches them through one client
(`core/llm/openai_compat.py`) rather than two code paths, and switching between them is a
configuration change. The warm-up is a completion requested with `max_tokens=0`: it
processes the preamble and populates the server's cache without generating anything. A
server that ignores a zero-token request simply moves that cost to the first hint, which
is harmless.

MLX generally prefills faster on Apple Silicon. [M0](../roadmap.md#m0-benchmark) measures
both and picks the winner on evidence, not on reputation.

## No retrieval in v1

The obvious instinct is to put the résumé and notes behind a retriever. Resist it.

The entire static corpus — résumé, job description, meeting agenda, personal notes — is
2–3k tokens. It fits in the context window whole, and once it is in the prefix cache it
costs nothing per hint. A retriever would add an embedding model to a memory budget that
has no room for one, add tens of milliseconds to a latency budget that has none to
spare, and introduce a failure mode where the relevant paragraph is the one that does not
get retrieved.

Retrieval earns its place when the corpus stops fitting — notes accumulated across fifty
past meetings, for instance. That is a real future feature and explicitly not a v1 one.

## Two presets, one model

The same weights serve two very different interaction styles, separated by system prompt
and sampling parameters:

| Preset | Output shape | Latency tolerance |
|---|---|---|
| **Conversational** | 3–5 fragments, keywords not sentences | Hard: under 1.5 s or it is noise |
| **Technical** | Approach, then code sketch | Softer: you are at a whiteboard or editor |

A conversational hint that reads like a paragraph fails even when it is correct, because
you cannot read a paragraph and maintain eye contact at the same time. The prompt has to
enforce brevity explicitly; models do not default to it.

## Speculative generation

The naive design waits for you to press a key. By then the other party has been silent
for a second, and the full latency budget starts from zero.

Instead, the core starts generating when the VAD reports end-of-turn on the `far` lane.
By the time you decide you want a hint, the first tokens already exist. If the other party
resumes speaking, the in-flight generation is cancelled and discarded.

The cost is wasted compute on discarded generations. On a dedicated machine that is
capacity nobody else was using, which makes it close to free.

## Questions and long calls

Besides hints, the console takes typed questions about the call: "what did they say the
budget was?", forty minutes after it was said. A hint can afford to forget — its window
(above) drops the oldest lines when the transcript outgrows it — but a question cannot,
because the start of the meeting is exactly what it will be asked about.

An hour of speech is tens of thousands of characters, more than fits in the 16k context
(`--ctx-size 16384`) beside the preamble. So the assistant keeps the call in two parts
(`core/session/memory.py`):

- **Notes**: short summaries of closed blocks of the conversation, oldest first.
- **Literal**: every line after the last summarized block, word for word.

When the literal part passes `[llm] memory_compact_chars` (8000), its oldest
`memory_block_chars` (4000, whole lines, never the newest) are summarized into a note.
When the notes pass `memory_notes_chars` (20000, about 4,800 tokens measured with the
hint model's tokenizer), two neighbouring notes are merged into one: the oldest pair at the
same level, like the carries of a binary counter, so each line goes through about log2(n)
merges rather than the oldest note going through every one. A question is given the preamble, the notes, the literal part, the last three questions with
their answers, then the question.

The design follows the append-only rule rather than the obvious alternative of one running
summary rewritten each time:

- A note is **appended** and never edited. Between two compactions consecutive questions
  share their prompt up to the last line spoken, and a compaction costs one cache miss from
  where the summarized block used to start — the same trade as the hint window's jump.
  Rewriting a single summary would move every token after it on every compaction. Merging
  notes does rewrite the prefix; with the defaults the first merge comes after about an
  hour and a half of speech (estimate, from measured note sizes of 600 to 1,400
  characters).
- The notes budget stays below what 16k would hold because of prefill. With a cold cache
  a question prefills everything, and the reference Mac does about 600 tokens a second:
  notes at 20000 make the normal worst case ~7,500 tokens, about 12.5 s, inside the 15 s
  first-token deadline. 30000 would be ~17 s. When the cache is warm (llama-server's
  `--cache-ram`, on by default) the first token came in about 0.9 s. With an 8k context,
  set `memory_notes_chars = 12000`.
- A summary is given its block and nothing else. Giving it the previous note "for
  continuity" made the 2B model copy that note instead of summarizing, and lose a whole
  block of facts.
- Summaries are written **in the background, never when a question is asked**, so a
  question does not wait for one. They run only while no hint and no question is in
  flight, and anything that needs the model cancels them; the block is cut again at the
  next idle moment. The reference server runs one slot (`--parallel 1`), so a summary
  running beside a hint would make the hint wait.
- Every request — prefill, hint, question, summary — opens with the same system message,
  so whichever ran last leaves the preamble in the cache for the next.
- A summary that fails is retried every 30 seconds, and the console is told once
  (`compact_failed`). Meanwhile questions see the literal part up to
  `memory_literal_cap_chars` (16000), dropping its oldest lines and saying so in the
  prompt and in the console. A question always works, even with less of the call.
- The notes are written into the session recording, so an answer can be checked
  afterwards against what the model was given.

This is not retrieval: nothing is embedded or searched, and the notes are always in the
prompt whole.

!!! warning "Measured on synthetic text only"
    `bench/results/2026-11-19-ask-eval.md`: on a synthetic 27-minute Spanish meeting, with
    gemma-4-E2B on the reference Mac, questions with notes found 15 of 16 facts (twice)
    against 9 for the hint window, with no invented answers, and a summary took 3 to 7 s.
    **Merging loses facts**: under compaction pressure that stands in for a call well past
    an hour, notes that had to merge did no better than the window (10 to 12 of 16); with
    the room a 16k context gives, they kept 15 and 16 of 16 (with 0 and 1 merges). So calls
    up to about an hour and a half are the supported case; past that, the oldest details
    fade. Notes also confuse
    who said what between the two people on the `them` lane. Not measured: real speech,
    a real hour, other models.
