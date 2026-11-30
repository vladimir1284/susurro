# Protocol

The core exposes two WebSocket endpoints and serves the console as static files. Default
port `8723`.

Both endpoints require a shared token, passed as `?token=…`. This is LAN-level protection
only — see [Overview](overview.md#network-assumptions).

## Capture endpoint

`ws://core:8723/capture?token=…`

Client to core. One connection **per lane**, so a capture client opens two.

### Hello

The first message is JSON and establishes the lane:

```json
{
  "type": "hello",
  "protocol": 1,
  "session_id": "2026-11-13T14:02:11Z-a4f1",
  "lane": "mic",
  "codec": "opus",
  "sample_rate": 16000,
  "frame_ms": 20,
  "client": "susurro-capture-linux/0.1.0"
}
```

`lane` is `mic` or `far`. The core replies `{"type":"ready","protocol":1}` or sends an
error and closes.

### Audio frames

Every subsequent message is binary:

```
┌────────────────────────┬──────────────────────┐
│  capture timestamp     │   Opus packet        │
│  uint64 LE, microsec.  │   (20 ms, variable)  │
└────────────────────────┴──────────────────────┘
       8 bytes                   N bytes
```

The Opus packet is capped at 4000 bytes. Speech at 16 kHz mono is far under that; the cap
exists so a stream that has gone wrong fails loudly instead of being fed to a model.

The timestamp comes from the client's monotonic clock at capture time, not from wall
clock. The core uses it for ordering within a lane and for measuring jitter; it does not
assume the two clients' clocks agree.

!!! note "Open question"
    Cross-machine lane alignment is unresolved. In the reference setup both lanes come
    from the same client and therefore share a clock, so this does not block
    [M1](../roadmap.md#m1-spine). It becomes real if lanes ever originate on different
    machines.

## Console endpoint

`ws://core:8723/console?token=…`

Bidirectional JSON. No binary frames.

### Core to console

```json
{"type":"transcript.partial","lane":"far","text":"so tell me about a time when","t":12.40}
{"type":"transcript.final","lane":"far","text":"So tell me about a time when you disagreed with a teammate.","t":12.40,"dur":3.10,"seq":41}
{"type":"hint.start","hint_id":"h-93","trigger":"speculative","mode":"conversational"}
{"type":"hint.delta","hint_id":"h-93","text":"- Migration rollback, Q2\n"}
{"type":"hint.end","hint_id":"h-93","reason":"complete","tokens":38,"ttft_ms":780}
{"type":"hint.end","hint_id":"h-93","reason":"cancelled"}
{"type":"ask.start","ask_id":"q-4","question":"What did they say the budget was?"}
{"type":"ask.delta","ask_id":"q-4","text":"40k for phase one, "}
{"type":"ask.end","ask_id":"q-4","reason":"complete","tokens":27,"ttft_ms":1400}
{"type":"context","notes":6,"literal_lines":41,"compacting":false,"omitted":false}
{"type":"note","note_id":"n-3","text":"ask for the RHI sample file","t":734.2}
{"type":"profiles","profiles":[{"id":"backend-role-acme","label":"Acme — senior backend","language":"en","mode":"conversational"}]}
{"type":"profile","profile":{"id":"backend-role-acme","label":"Acme — senior backend","language":"en","mode":"conversational","context":{"resume":"…"}}}
{"type":"sessions","recording":false,"sessions":[{"session_id":"2026-11-13T14-02-11Z","profile_id":"backend-role-acme","started_at":"2026-11-13T14:02:11+00:00","ended_at":"2026-11-13T14:48:02+00:00","lines":84,"hints":11}]}
{"type":"export","session_id":"2026-11-13T14-02-11Z","markdown":"# Session …"}
{"type":"state","session":"live","stt":"ready","llm":"ready","lanes":{"mic":"up","far":"up"},"bleed_ratio":2.0,"hints_auto":true}
{"type":"error","code":"lane_busy","detail":"lane 'mic' is already connected"}
```

`hint.end` with `reason: "cancelled"` is the normal outcome of a speculative generation
the other party interrupted. The console discards the partial hint rather than showing it.

`ttft_ms` is the measured time from the hint being asked for to its first token — not from
the request reaching the model, since scheduling and prompt assembly are latency the user
waits through too. It is present on a cancelled hint as well, when generation got that far:
an abandoned hint still measured the model. This is the number
[M2's gate](../roadmap.md#m2-manual-hint) is stated in.

A hint has two deadlines. If no first token arrives within eight seconds, or the whole
thing has not finished within twenty, it ends with `reason: "error"`. Both are generous
against the one-second budget — they exist to catch a stuck model, not to enforce quality.
A suggestion arriving after them is not late, it is noise, and a console left saying
"writing…" for the rest of a call is worse than one that says it failed.

### Questions

A question typed into the console (`ask.request`) is answered about the conversation so
far, in a thread separate from hints. The core echoes the question in `ask.start`, so every
console shows the same thread, then streams the answer as `ask.delta` and ends it with
`ask.end`. The reasons are a hint's, but a cancelled answer stays on screen as far as it
got: it was asked for on purpose. One answer is written at a time; a new question
supersedes the one in flight.

The model has one cache slot, so questions, hints and summaries take turns:

- A question cancels a **speculative** hint in flight, and no speculative hint starts while
  an answer is being written. A hint the user asked for is not cancelled: it finishes, and
  the question waits behind it at the model server.
- `hint.request` cancels a question in flight. Pressing the hint key means the conversation
  needs the model now.
- Summaries run only while nothing else does, and anything else cancels them.

An answer has two deadlines, looser than a hint's: fifteen seconds to the first token,
sixty in all. Neither is measured; they exist so the console is never left saying
"writing…".

A question is given the profile, then **notes** summarizing the oldest part of the call,
then every line since, word for word, then the last three questions with their answers, so
a follow-up has something to follow. The notes are written in the background as the call
grows, while the model is otherwise idle (see
[Inference](inference.md#questions-and-long-calls)). `context` reports where that stands:
how many notes there are, how many lines are carried literally, whether a summary is being
written, and `omitted: true` when summarizing has fallen so far behind that the oldest
unsummarized lines are being left out of questions. The console shows it, because an
answer drawn from a summary is less reliable than one drawn from the words, and the reader
should know which they are getting.

A question is at most 2000 characters, and blank ones are refused.

### Console to core

```json
{"type":"hint.request","mode":"conversational"}
{"type":"hint.cancel","hint_id":"h-93"}
{"type":"ask.request","question":"What did they say the budget was?"}
{"type":"ask.cancel","ask_id":"q-4"}
{"type":"bleed.set","ratio":3}
{"type":"hints.auto","enabled":false}
{"type":"note.add","text":"ask for the RHI sample file"}
{"type":"session.config","profile_id":"backend-role-acme","language":"en","mode":"conversational"}
{"type":"session.start"}
{"type":"session.stop"}
{"type":"profiles.request"}
{"type":"sessions.request"}
{"type":"session.export","session_id":"2026-11-13T14-02-11Z"}
{"type":"session.delete","session_id":"2026-11-13T14-02-11Z"}
{"type":"profile.request","profile_id":"backend-role-acme"}
{"type":"profile.save","profile_id":"backend-role-acme","label":"Acme — senior backend","language":"en","mode":"conversational","context":{"resume":"…","role":"…","notes":"…"}}
```

## Audio devices

When the core runs on the machine with the microphone and the meeting, it can capture
both lanes itself (`core.devices`, on by default where a PulseAudio-compatible server
answers; `[capture] local = false` turns it off). The console then picks each lane's source,
sees a live level for every source, and changes device mid-call without stopping the
session. `susurro-capture` is still how a replay, or a lane captured on another machine,
reaches the core; a lane it holds is reported `busy` here and taken over when it
disconnects.

```json
{"type":"devices.open"}
{"type":"devices.close"}
{"type":"devices.select","lane":"mic","source":"alsa_input.usb-MV-SILICON_fifine_Microphone-00.analog-stereo"}
{"type":"devices.select","lane":"far","source":"auto"}
{"type":"devices.probe","lane":"mic"}
{"type":"devices","sources":[{"name":"alsa_input.usb-MV-SILICON_fifine_Microphone-00.analog-stereo","label":"fifine Microphone","kind":"input","default":false,"apps":[]},{"name":"bluez_sink.41_42.a2dp_sink.monitor","label":"Monitor of headset","kind":"monitor","default":false,"apps":["chrome"]}],"lanes":{"mic":{"selected":"alsa_input.usb-MV-SILICON_fifine_Microphone-00.analog-stereo","source":"alsa_input.usb-MV-SILICON_fifine_Microphone-00.analog-stereo","status":"ok"},"far":{"selected":"auto","source":"bluez_sink.41_42.a2dp_sink.monitor","status":"ok"}},"recommended":{"mic":{"source":"alsa_input.usb-MV-SILICON_fifine_Microphone-00.analog-stereo","reason":"loudest_input"},"far":{"source":"bluez_sink.41_42.a2dp_sink.monitor","reason":"call_app"}},"probe":{"state":"heard","source":"alsa_input.usb-MV-SILICON_fifine_Microphone-00.analog-stereo"}}
{"type":"levels","levels":{"alsa_input.usb-MV-SILICON_fifine_Microphone-00.analog-stereo":{"peak":-18.2,"rms":-37.5,"fault":null}}}
```

`devices.open` meters every source until `devices.close` or the console disconnects; without
it only the sources a lane uses are open, so an idle core does not hold every microphone on
the machine. `devices` is sent on connecting, on `devices.open`, and whenever a selection,
a source's health or the device list changes. `levels` arrives ten times a second while
anything is metered: peak and RMS in dBFS since the previous one, floor `-90`.

`devices.select` takes a source name, `null` to stop capturing that lane here, or `"auto"`
for the far lane only: the monitor of the sink a browser or call application plays through,
followed when it moves (a Bluetooth headset connecting or dropping). A lane's `status` is
`ok`, `retrying` (its source ended or failed and is being reopened, with backoff — a lane
never dies in silence), `busy` (held by a capture client) or `off`.

`fault` flags what was seen on real devices: `zeros` is an input that has delivered exact
digital silence for two seconds (a real microphone always has a noise floor; monitors are
exempt, an idle sink is silent), `dc` a mean offset above 5 % of full scale.

`recommended.*.reason` says how much to trust the suggestion: `call_app` (the sink a call
plays through), `default_sink`, `speech` (a speech probe heard the user on that input),
`default_source` (the system default input, measured and healthy), `loudest_input` (the
default is faulty or missing), `unmeasured` (a guess: open the panel to measure), `none`.

Between two working microphones only the user's voice tells which one they speak into.
`devices.probe` (mic lane only) meters every input for three seconds while the user speaks.
The input that wins must rise at least 10 dB above its own quietest moment, counting the
level just before the probe, and reach -50 dBFS; among those that do, the loudest wins,
since a laptop's built-in microphone hears the user too, from further away. `probe` in
`devices` is `null` before any probe, then `{"state":"listening","seconds":3}`, then
`{"state":"heard","source":…}` or `{"state":"silent"}`. The probe recommends; it never
selects. A heard input stays recommended while it is present and healthy.

What the console selects is kept across restarts of the core, in
`~/.local/state/susurro/devices.json` by default (`[capture] remember`: a path, or `false`).
A `mic` or `far` named in `[capture]` wins over it.

## Recorded sessions

**Off by default.** This project's argument is that a conversation stays on machines you
own; writing every meeting to disk unasked would undercut it. Recording is switched on in
the core's configuration, and `sessions` carries a `recording` flag so the console can say
when it is happening — a tool that quietly records conversations is not one anybody should
trust.

A recorded session is one JSON file holding the profile it used, when it ran, the committed
transcript, the hints with their metrics, the questions with their answers, and the notes
the assistant summarized the call into, so an answer can be checked afterwards against what
the model was actually given. `session.export` renders Markdown from it on
demand rather than storing a second copy, and `session.delete` removes it: deleting has to
be as easy as recording. An empty session is not written at all, so an accidental start
does not bury the ones that matter.

The file is written as the call goes, not only when it stops: after every final line and
every ended hint the core rewrites it atomically, so a crash, a Ctrl-C or a power cut
leaves everything up to the last of those. A session that was cut short has no `ended_at`.
Nothing is written at all unless recording is on.

A cancelled hint is recorded too. Afterwards it is useful to see what the thing was about
to say and whether abandoning it was right.

## Profiles

`profiles` carries labels only; `profile.request` fetches one in full, context included,
for the editor. `profile.save` writes it, creating the profile if the id is new, and the
core answers with a fresh listing — to the saving console first, then to every other one,
since two screens is a normal setup and a stale picker is a trap.

A save is refused for the profile a **live** session was built from. Its context is
already prefilled into the model's cache, so saving over it would leave the console
showing text the model has never seen, with nothing to indicate it. Other profiles can be
edited mid-session.

!!! warning "This makes the token a write credential"
    `profile.save` writes files on the core machine. Anyone who can reach the port and
    holds the token can create and overwrite profiles. Profile ids are rejected if they
    could address anything outside the profile directory — checked both here and in the
    profile store — but that is containment, not authentication. See
    [Overview](overview.md#network-assumptions).

`bleed_ratio` is the loudspeaker rule on the mic lane as it stands
([Audio](audio.md#loudspeakers)); `0` means off. `bleed.set` changes it, from `0` to `8`, at
any time including mid-session, and every console is sent the new `state`. It is not saved.

`hints_auto` says whether a hint starts by itself when the other party stops talking.
`hints.auto` turns it off and on at any time, mid-session included; every console is sent the
new `state`, and it is not saved. Turning it off also cancels a speculative hint in flight.
The hint key (`hint.request`) and questions work either way, because they are asked for.

`note.add` keeps a note the user typed, only during a live session (outside one it is refused
with `bad_transition`). The core stamps it with `t`, seconds since `session.start`: the clock
transcript lines carry, so a note sorts among the lines it was written next to. Every console
is sent it as `note`. A note is at most 2000 characters, and blank ones are refused. A
recording keeps notes in `user_notes`; the export shows each one where it was typed and lists
them all again at the end.

`state` reports what the two models are actually doing. `stt` is `loading` while weights
are being read — a first run downloads them, which takes minutes — and `ready` afterwards.
`llm` is `unknown` until something has spoken to the model server, then `ready` or
`unavailable` depending on whether it answered. Both said `ready` unconditionally until a
session was started against a server that was not running.

A console is greeted with `profiles` before `state`, so it can offer a choice rather than
requiring the id to be known in advance. `profiles.request` asks for the listing again. A
profile whose file is unreadable is left out and logged: one bad file must not leave the
console with an empty picker.

A console that connects while a session is live is also sent that session so far: every
`transcript.final` in order, then, if a hint is being written, its `hint.start` and one
`hint.delta` carrying the text written up to now, then every question of the session with
its answer so far, every note, and a `context` report. A phone whose screen locked mid-call
comes back with the conversation instead of a blank page. Partials are not replayed. An
event broadcast in the instant between connecting and the replay can arrive twice.

`session.config` must arrive before `session.start`, because it determines the static
preamble that gets prefilled into the
[prompt cache](inference.md#prompt-cache-is-a-requirement-not-an-optimization). Changing
it mid-session invalidates that cache and is therefore rejected, not silently honoured.

## Error codes

Every error the core sends carries one of these. The list is exhaustive and checked by a
test: a code in the source that is missing here, or a code here that nothing emits, fails
the suite.

| Code | Means |
|---|---|
| `unsupported_version` | The client speaks a protocol version this core does not. Checked before anything else about the message, so a newer client is told the useful thing. |
| `malformed_message` | A JSON message was unparseable, had the wrong shape, or carried an unknown field. |
| `malformed_frame` | A binary frame was too short, had an out-of-range timestamp, or an empty or oversized payload. |
| `decode_failed` | An Opus packet would not decode. One bad packet is reported and skipped; the lane stays up. |
| `lane_busy` | Something is already connected on that lane. |
| `device_error` | A device command reached a core that does not capture devices itself, named a source that does not exist, or asked for `auto` on the mic lane. |
| `bad_transition` | A command arrived in a session phase that does not allow it — a hint with no live session, `session.config` while live. |
| `bad_request` | A profile is missing, invalid, or disagrees with the `session.config` that named it. |
| `llm_unavailable` | The model server did not answer when the session started. Transcription still works; hints will not until it is back. |
| `stt_failed` | A recognition pass raised, or the speech backend would not warm up at `session.start` (the session then stays `configured`). A failed pass leaves the lane up: a transcription hiccup must not become a dead microphone for the rest of a call. |
| `history_failed` | Recording is disabled, or a recorded session is missing or unreadable. |
| `hint_failed` | Generation raised. The matching `hint.end` carries `reason: "error"`. |
| `ask_failed` | Answering a question raised, missed a deadline, or produced nothing. The matching `ask.end` carries `reason: "error"`. |
| `ask_unavailable` | The configured model backend cannot answer questions. Both shipped backends can. |
| `compact_failed` | Summarizing the earlier conversation failed. Sent once until a summary succeeds; it is retried every 30 seconds meanwhile. Questions still work, with less of the call. |
| `protocol_error` | Base code; not emitted directly. |

## Profiles

A profile is the static context for a session, stored on the core:

```json
{
  "id": "backend-role-acme",
  "label": "Acme — senior backend",
  "language": "en",
  "mode": "conversational",
  "context": {
    "resume": "…",
    "role": "…",
    "notes": "…"
  }
}
```

`language` is `en` or `es`, and it is the whole of the language configuration: a session is
in one language from start to finish. The core uses it to select the recognizer at
`session.start` — see [One language per session](audio.md#one-language-per-session) — and
to pick the system prompt the hints are written in. There is no auto-detection and no
mid-session switch; changing the language means stopping and starting a new session.

`mode` is `conversational`, `technical` or `business`, and sets the shape of the hints
rather than their content.

Profiles are plain files on disk. There is no database, because there is no scale problem
to solve: a user has a handful of profiles, not thousands.
