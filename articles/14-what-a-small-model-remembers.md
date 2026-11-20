# Giving a small model a memory of the whole meeting

*Draft for LinkedIn. Not posted — review before publishing. Numbers are from one synthetic meeting, one Mac mini and two runs per setting; no real speech yet.*

---

My copilot now takes typed questions during a call: "what did they say the budget was?", forty
minutes after they said it. The hints it already gives can afford to forget. They only need the
last few minutes. A question cannot, because the start of the meeting is exactly what it gets
asked about.

An hour of speech does not fit in a small model's context. So I did what coding assistants do
when a long session fills up: summarize the oldest part into notes, keep the recent part word for
word, and merge notes when they pile up. The model is a 2-billion-parameter Gemma on a Mac mini,
the same one that writes the hints, and summaries only run while it has nothing else to do.

Then I measured it, and three of my assumptions were wrong.

## How I measured

I wrote a 27-minute Spanish client meeting with facts planted early (a machine's rate, the
previous integrator's name, a 48-hour outage), two facts that change near the end (the budget is
cut, the visit moves), and two questions about things nobody said. Sixteen questions in all,
asked at the end, scored by whether the expected fact appears in the answer. The baseline is what
a hint sees: the last few minutes and nothing else.

## What was wrong

**More context made the summaries worse.** I gave each summary the previous note "for
continuity". The small model copied that note instead of summarizing its own block, ran out of
tokens, and one block's facts never reached any note. First run: 11 of 16, against 9 for the
baseline. With the previous note removed: 16 of 16. The fix was deleting a feature.

**My size estimate was off by a factor of three.** I had assumed notes of about 600 characters
and a first merge past two hours. They measured 600 to 1,400, and the first merge came at about
35 minutes.

**Merging loses facts, every time.** I traced it fact by fact: the block note had it, and the first
merge that included that note dropped it. A summary of a summary is a lossy copy of a lossy copy.
I changed the merge order so each line goes through as few merges as possible. It helped a little,
if at all: 12 and 10 of 16 under heavy compaction, against 10 for the baseline.

## The fix was room, not prompts

What worked was needing fewer merges. Doubling the context from 8k to 16k tokens cost 66 MB of
memory. This model's attention mostly looks at a sliding window, so its cache barely grows. In
the same heavy setting, with room for the notes, it scored 16 and 15 of 16, with 0 and 1 merges.
It also answered the budget question with its history, "45,000, then cut to 38,000", from a note.

There was a cost I almost missed. With a cold cache the Mac reads the prompt at about 600 tokens
a second, so a question carrying two hours of notes would wait 17 seconds for its first word.
That is past the deadline I had set. So the notes budget is lower than the context allows: about
an hour and a half before the first merge, roughly 12 seconds in the worst cold case, and 0.9
seconds when the server's cache still holds the prefix, as it did on every question after the
first.

## Found on the way

Two of 260 requests through my SSH tunnel failed with "Server disconnected", on reused
connections. With a new connection per request it was 0 of 300. In a live call each of those
would have been a hint that never arrived. That bug had nothing to do with questions. The
benchmark found it because it sends hundreds of requests in a row.

## What I won't claim

- **It is synthetic text.** No speech recognizer, no errors, no real hour. It is an upper bound.
- **Keyword scoring.** It checks the right fact is there, not that the answer is good. It missed
  the notes saying "the plant manager calls Dana" when the shift lead calls the plant manager.
  Two people share one audio lane, and the notes mix them up.
- **Two runs per setting.** A difference of one question is noise.
- **Past an hour and a half the oldest details still fade.** I moved the limit. I did not remove it.
- **Zero invented answers** on the trick questions, in every run. That one I am glad to report.

## The question for you

When you add a memory to a model, measure what the summaries drop, not just whether the answers
look right. Mine looked fine until I traced single facts through each step. Every loss was at a
step I had designed to help.

---

*Susurro is open source under AGPL-3.0: github.com/vladimir1284/susurro*
