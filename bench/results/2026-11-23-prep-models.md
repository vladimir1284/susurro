# Meeting preparation: which local model can draft it

Mac mini M4 16 GB, 2026-11-23 ~20:45-21:03 local. Task: from the operator's loose notes for
the 2026-11-23 meeting (a research meeting with a colleague), produce a preparation as JSON (context, agenda,
vocabulary, participants, sensitive points). Reference: `profiles/<real-profile>.json`,
which a much larger cloud model drafted that day. Scored by hand-made keyword lists: topics
covered (of 9) and vocabulary terms recovered (of 22). This rewards coverage, not truth; the
invented content listed below was found by reading the outputs.

**One run per model, one set of notes.** Good enough to rule models out, not to rank close ones.
Raw outputs were in a session scratchpad and are gone; only this summary remains.

| model | runtime | time | topics /9 | vocab /22 | memory | notes |
|---|---|---|---|---|---|---|
| **qwen3.5-9b, no reasoning** | Ollama | 110 s (~12 tok/s) | **9** | **20** | not measured* | most complete |
| gemma-4-12B, no reasoning | llama.cpp | 88 s | 8 | 20 | 7.7 GB | short context (810 chars) |
| gemma-4-E2B (hint model) | llama.cpp | 16 s | 7 | 12 | 2.7 GB | invented `RegularSearch.java`; one participant only |
| LFM2 2.6B | llama.cpp | 27 s | 6 | 3 | 2.1 GB | invented terms ("mucs", "mscs") |
| LFM2.5 1.2B | llama.cpp | 7 s | 0 | 0 | 1.1 GB | useless for this |
| qwen3.5-9b / gemma-4-12B, reasoning on | — | ≥ 4 min | — | — | — | spent the 3000-token budget thinking, no JSON |

\* The figure taken was `ollama serve`'s RSS, not the model's. A 9B Q4 should be ~6-7 GB; unverified.

## Invented content (found by reading, not by the score)

- qwen and gemma-12B both split one conference named in the notes into three different venues.
- qwen gave the operator the role "investigador principal" (not in the notes) and put
  a stray domain term in the vocabulary.
- gemma-12B called the colleague the "investigador principal" (not in the notes).

## Decision (operator, 2026-11-24)

- **qwen3.5-9b without reasoning** drafts preparations, and is the candidate for the
  post-meeting transcript cleanup (plan task 6, step 5b).
- **gemma-4-12B is dropped**: too big and slow for no gain over qwen.
- Pending: prompt work against invention (e.g. "use only what the notes say; leave a
  field empty rather than guess"; roles and affiliations only when stated). Re-measure
  with the same notes after that. The operator reviews every preparation regardless.
