# Audio pipeline

## Two lanes, never mixed

The capture client opens two independent streams and keeps them separate all the way
through transcription:

| Lane | Source | Speaker |
|---|---|---|
| `mic` | Microphone input | You |
| `far` | System output loopback (what the meeting app plays) | Everyone else |

This is the single most valuable decision in the pipeline, because it makes speaker
diarization free and exact. There is no neural diarizer, no clustering, no embedding
model, and no class of error where the system attributes the interviewer's question to
you. The operating system already knows who is speaking; capturing the lanes separately
just avoids throwing that information away.

It also supplies the trigger for automatic hints. "The other party stopped talking" is a
voice-activity event on the `far` lane alone — trivially detectable, and impossible to
express cleanly on a mixed stream.

### Platform backends

| Platform | `mic` | `far` |
|---|---|---|
| Linux | PulseAudio source (`parec`), or PipeWire | Monitor of the default sink (`@DEFAULT_MONITOR@`) |

**macOS is not built.** `capture/backends/` has `file`, `pulse` and `pipewire`; there is no
CoreAudio backend. Whether to build one is an open decision. If it is, macOS has no system
loopback of its own, so a virtual audio device (BlackHole or equivalent) would be a setup
prerequisite. On Linux the monitor source exists by default and needs no extra software.

## Format and transport

Each lane is resampled to **16 kHz mono**, encoded with **Opus** at roughly 24 kbit/s, and
sent as binary WebSocket frames. 16 kHz is what the speech models consume; sending
anything higher wastes bandwidth and gets downsampled anyway.

Each frame carries a 20 ms packet prefixed with the client's monotonic capture timestamp,
so the core can order and align lanes without trusting arrival time. See
[Protocol](protocol.md#capture-endpoint).

## Voice activity detection

[Silero VAD](https://github.com/snakers4/silero-vad) runs per lane on the core, in
`core/vad.py`, ahead of the recognizer. It runs on the core rather than in the capture
client for the same reason everything else does: the client stays trivial to port, and a
2 MB detector costs nothing next to the models already resident.

It produces two things:

1. **Segment boundaries**, so a transcription pass is given speech rather than silence (see
   [below](#the-detector-decides-what-the-recognizer-hears)).
2. **End-of-turn events on the `far` lane**, which start a hint before anyone asks for
   one.

The second is why this is a separate component rather than something left to the
recognizer. faster-whisper has its own VAD filter and it answers the first question well
enough, but only as a side effect of a transcription pass that runs about once a second.
A speculative hint that waits for that has already spent most of its latency budget.

### Hysteresis in both directions

A raw per-window probability is not usable as an event. Both edges are smoothed, for
different reasons:

| Edge | Default | Why |
|---|---|---|
| Opening an utterance | 2 windows (~64 ms) | A door closing is not speech. |
| Closing one | 24 windows (~768 ms) | The pauses inside a sentence are longer than people expect. At 16 (~512 ms) a recorded question was cut at its comma. |

The closing number is the one that matters. Set it too low and end-of-turn fires during a
breath, mid-sentence — the single most annoying failure this component can have, because
it produces a confident hint about half a question.

### Loudspeakers

With speakers instead of headphones, the microphone hears the other person a moment after
their own lane does, and the recognizer writes their words down as the user's. The far lane is
a clean copy of what the speakers play, so while it is loud, a mic frame that is not clearly
louder than it is replaced by silence before the detector or the recognizer sees it
(`core/bleed.py`). The test is relative, not a fixed level, because bleed and the far lane
scale together with the speaker volume.

| Setting | Default | Meaning |
|---|---|---|
| `[vad] bleed_ratio` | 2.0 | Mic frames below this multiple of the far lane's level (held 0.6 s) are silenced. `0` turns it off. |
| `[vad] bleed_far_floor` | 250 | Raw RMS under which the far lane counts as silent and the rule stands down. Depends on capture gain; tuned on two calls. |
| `[vad] speculate_min_words` | 0 | A far turn of fewer words than this does not start a speculative hint. `0` = off. Unmeasured. |
| `[vad] speculate_min_turn_s` | 0.0 | Same, by duration of the turn. `0` = off. Unmeasured. |
| `[vad] speculate_skip_while_user_speaks` | false | Hold a speculative hint back while the mic lane is voiced. Unmeasured. |

On the recorded call, three lines of eleven on the mic lane that the user never said disappeared (one of them
"nos vemos en el próximo vídeo", invented from the far voice) and every line the user spoke
stayed, with the same error rate. In a synthetic mix of the user's voice over the far voice,
speech at about half the usual level was kept in 95 % of the frames at 2.0 and speech at a
fifth of it in 57 %, so a quiet user talking over the other person can lose words. The rule
also depends on where the microphone is: next to the speakers, the bleed is louder than the
ratio expects and gets through. Headphones remain the better answer. One recording; these are
measurements, not guarantees.

The right ratio depends on the room, and only the person in the call sees it going wrong:
the other side's words turning up in their own lane. So the console can change it at any
time, before or during a call, with the `speakers` control next to the profile picker
(`bleed.set` in the [protocol](protocol.md)). It applies from the next audio frame; lines
already transcribed stay as they were. It steps through 0 (off), 1, 1.5, 2, 3, 4, 6 and 8,
and is not saved: a restarted core starts again from `bleed_ratio`. Raise it when the
speakers get through, lower it when your own quiet words go missing.

### Running it without torch

The `silero-vad` package declares a hard dependency on torch, which is an enormous thing
to install for a 2 MB model, on a machine already short of memory. Its wheel also ships
the ONNX file, so Susurro loads that directly through `onnxruntime`:

```bash
pip install --no-deps silero-vad==6.2.3 onnxruntime
```

An energy threshold is available as `backend = "energy"` for setups without the model. It
is honest about what it is: a loudness test that cannot tell a voice from a slammed door.
It exists because it is deterministic, which makes it what the tests use, and it is a
reasonable fallback on a quiet line. `backend = "off"` disables end-of-turn detection
entirely, which leaves hints manual and everything else working.

## Speech recognition

The recognizer consumes a **sliding window with overlap**, not fixed independent chunks.
Fixed chunks cut words at boundaries, and Whisper-family models hallucinate confidently on
chunks that contain only silence or a fragment. The window advances roughly every second
and re-decodes an overlapping region, so a word split across the boundary is still seen
whole in the next pass.

### Recognition runs off the event loop

A transcription pass takes hundreds of milliseconds. Run inline on the server's event
loop, that stalls audio ingestion and the console along with it — frames queue up behind
the recognizer and the whole thing looks frozen while it works.

So `Recognizer.feed` and `flush` are called on a worker thread, serialized by a lock: a
model is not safe to call from two threads at once, and serializing also keeps the two
lanes' segments in order.

`warmup()` loads the weights once at `session.start`, before anything reports the session
live. A first run downloads the model, which takes minutes; doing that once audio is
already arriving is indistinguishable from a hang. While it happens the core reports
`stt: "loading"` in its state, so the console can say so.

This was wrong for a while and no test caught it, because the scripted recognizer used in
tests returns instantly. A fake that is faster than the real thing hides exactly this
class of bug.

Each lane produces two kinds of output:

- `transcript.partial` — the current best guess, replaced on every pass, rendered greyed
  out in the console.
- `transcript.final` — committed text for a closed segment, never revised.

Only finals enter the language model's context. Feeding partials in would mean rewriting
the prompt on every pass, which destroys the prefix cache that
[Inference](inference.md#prompt-cache-is-a-requirement-not-an-optimization) depends on.

### The detector decides what the recognizer hears

Frames are not all sent to the recognizer. While nobody is speaking they are held back; when
the detector opens an utterance, the last 300 ms are released first (the detector needs a
few windows to be sure, and the first sound of a sentence is already behind it by then), and
the utterance is closed the moment the detector hears it end, not after the recognizer's own
silence timer. That close happens before anything reacts to the turn ending, so a speculative
hint is written against a transcript that already holds the sentence it answers.

This is not only tidiness. Left to decode every lane continuously, silence included, the
recognizer re-decodes a window of up to 12 s every second on both lanes. A whisper.cpp server
answers one request at a time, so on a recorded call the queue grew until a request timed out,
and silence is also what these models invent words from. On that recording the same audio went
from 75 decode requests keeping the server busy 43 s for 37 s of audio to 15 requests and 8 s.

With `backend = "off"` there is no detector and the recognizer hears everything, as before.
Segment times follow one session timeline shared by both lanes: each frame is stamped on
arrival, in seconds since `session.start`, and never earlier than one frame after the lane's
previous one. They keep counting through the silence that was never decoded and through gaps
(a reconnection, dropped frames), and a lane that connects late starts where the call is, not
at zero.

### Reading is separate from recognizing

A lane's socket is read by one task and its audio recognized by another, joined by a queue.
When the read loop itself awaited the recognizer it stopped reading whenever Whisper was slow,
the websocket library stopped answering pings along with it, and the capture client gave the
lane up for dead after its 20 s keepalive timeout. A test pins this: with the stalled
recognizer, a ping is answered. What was already received is still transcribed when a lane
closes. The client, for its part, retries a lane the core still believes is held by its own
dead connection, instead of exiting.

### Falling behind real time

The partial interval counts audio, and audio keeps arriving while a slow decode runs. On a slow
model server the partials pile up one behind another and recognition falls further behind with
every second. Each lane therefore compares the audio it has processed with the wall time elapsed;
past 1.5 s behind, it stops asking for partials until it is within 0.5 s. Finals are never
withheld: a partial is a courtesy to the screen, and the final is what a hint is written from.

Measured by replaying a recorded call at real time with the model server taking about 1.5 s per
request, as it did live: finals arrived 59 s late on average without this and 6 s late with it.
It is a bound, not a cure: what remains is the final decodes themselves, each carrying a fixed
encoder cost of roughly half a second whatever the window length. `python -m bench.replay_call`
reproduces this against any two-lane recording.

### Vocabulary from the profile

A recognizer decodes toward what is common, so the words that matter most in a session are the
ones it hears as something else: "Modbus TCP" came out as "Mobbus", "TimescaleDB" as "Tyscale de
B". The profile already holds the text that names them. `core/session/vocabulary.py` lifts
candidate terms from it by shape (capitals inside a word, digits, acronyms, capitalised words
that do not start a sentence) and the core hands them to the recognizer at session start as its
initial prompt. On the recorded Spanish call, word error on the microphone lane went from 13.6%
to 5.5% and the key terms from 7/9 to 9/9, with no leakage of the prompt into the transcript.
One call, about 100 words per lane: a measurement, not a benchmark.

### One language per session

A session is in exactly one language, declared in the profile before the session starts.
Sessions are sometimes in Spanish and sometimes in English; a single call never switches
between them.

That assumption is worth stating explicitly, because it buys something real. A system that
has to survive mid-sentence language switching is forced to run a multilingual recognizer
at all times and to pay its cost on every session. A system that knows the language up
front can pick the cheapest recognizer that handles it.

### Model choice

| Model | Languages | Role |
|---|---|---|
| Parakeet TDT 0.6B | English only | Fast path for `language: "en"`. Substantially faster than Whisper where only English is involved. |
| `whisper-large-v3-turbo` | Multilingual | Used for `language: "es"` and as the fallback for anything Parakeet does not cover. |

The recognizer is selected from the profile's `language` field at `session.start` and does
not change while the session runs. Changing it would mean swapping a loaded model
mid-conversation, which costs seconds on a machine with no memory to spare for keeping
both.

[M0](../roadmap.md#m0-benchmark) measures both recognizers as first-class options rather
than treating the English one as a footnote. If Parakeet turns out to be meaningfully
faster, English sessions get that headroom back and can spend it on a larger language
model or a longer context.

!!! note "What happens if the assumption breaks"
    A speaker who switches language mid-call will be transcribed badly rather than
    detected and handled. This is a deliberate trade, not an oversight. The recovery is
    manual: stop the session, change the profile, start again.

## Latency budget

End-to-end, from the other party finishing a sentence to the first useful token on your
screen:

| Stage | Target |
|---|---|
| Capture + Opus + LAN | < 50 ms |
| VAD end-of-turn detection | ~100 ms |
| Recognizer final for the last segment | 300–500 ms |
| Model time-to-first-token (warm cache) | < 1000 ms |
| **Total** | **< 2 s** |

Two seconds is the ceiling for a hint that is still worth reading. The recognizer and the
model each own roughly half the budget, and the model half is the one at risk — see
[Inference](inference.md).
