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
{"type":"notes","notes":[{"note_id":"n-3","text":"ask for the RHI sample file","t":734.2}]}
{"type":"profiles","profiles":[{"id":"backend-role-acme","label":"Acme — senior backend","language":"en","mode":"conversational","chars":3120}],"budget_chars":29536}
{"type":"preamble","chars":3120,"text":"## BACKGROUND\n…"}
{"type":"profile","profile":{"id":"backend-role-acme","label":"Acme — senior backend","language":"en","mode":"conversational","context":{"resume":"…"}}}
{"type":"sessions","recording":false,"record":{"default":"off","from_console":true},"disk":{"used_bytes":174923776,"free_bytes":81234567168},"sessions":[{"session_id":"2026-11-13T14-02-11Z","profile_id":"backend-role-acme","started_at":"2026-11-13T14:02:11+00:00","ended_at":"2026-11-13T14:48:02+00:00","lines":84,"hints":11,"duration_s":2731.4,"audio_bytes":174923776}]}
{"type":"session","session":{"schema":4,"session_id":"2026-11-13T14-02-11Z","profile_id":"backend-role-acme","language":"en","mode":"conversational","started_at":"2026-11-13T14:02:11+00:00","ended_at":"2026-11-13T14:48:02+00:00","lines":[{"lane":"far","text":"Why did you leave?","t":12.4,"dur":2.1,"seq":1}],"hints":[],"questions":[],"notes":[],"user_notes":[{"note_id":"n-3","text":"ask for the RHI sample file","t":734.2}],"audio":{"lanes":["mic","far"],"rate":16000,"t0":0.0,"t1":2731.4,"bytes":174923776}}}
{"type":"export","session_id":"2026-11-13T14-02-11Z","markdown":"# Session …"}
{"type":"state","session":"live","stt":"ready","llm":"ready","lanes":{"mic":"up","far":"up"},"bleed_ratio":2.0,"hints_auto":true,"recording":"audio"}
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
{"type":"notes.clear"}
{"type":"session.config","profile_id":"backend-role-acme","language":"en","mode":"conversational","record":"audio"}
{"type":"session.start"}
{"type":"recording.set","level":"transcript"}
{"type":"session.stop"}
{"type":"profiles.request"}
{"type":"sessions.request"}
{"type":"session.export","session_id":"2026-11-13T14-02-11Z"}
{"type":"session.load","session_id":"2026-11-13T14-02-11Z"}
{"type":"session.delete","session_id":"2026-11-13T14-02-11Z"}
{"type":"session.delete_audio","session_id":"2026-11-13T14-02-11Z"}
{"type":"profile.request","profile_id":"backend-role-acme"}
{"type":"profile.save","profile_id":"backend-role-acme","label":"Acme — senior backend","language":"en","mode":"conversational","context":{"resume":"…","role":"…","notes":"…"}}
{"type":"profile.delete","profile_id":"backend-role-acme"}
{"type":"profile.preview","context":{"resume":"…","role":"…","notes":"…"}}
{"type":"models.request"}
{"type":"models.save","stt":{"backend":"whispercpp","base_url":"http://127.0.0.1:8081"},"llm":{"backend":"openai","base_url":"http://127.0.0.1:8080","model":"local","temperature":0.3,"context_tokens":16384},"assistant":null,"confirm_remote":false}
{"type":"models.reset"}
{"type":"models.check","draft":{"llm":{"backend":"openai","base_url":"http://192.168.1.20:11434","model":"qwen3.5:9b"}}}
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
own; writing every meeting to disk unasked would undercut it. A session records one of
three levels: `off`, `transcript`, or `audio` (the transcript and both lanes' audio). The
configuration sets the default (`[session] record`, `record_audio`); `session.config` may
choose another for the next session with `record`, unless `[session] record_from_console =
false`, in which case it is refused (`bad_request`). The choice lasts one session. `state`
says what the live session is writing right now, in `recording`, so the console can say when
it is happening — a tool that quietly records conversations is not one anybody should
trust. `sessions` says the default level, whether the console may choose (`record`), and
the disk space the recordings use and have left (`disk`); its `recording` flag says whether
the configuration records by default.

`recording.set` changes the level of the live session without stopping it. Lowering is
always allowed: if the other party asks not to be recorded, that has to be possible
mid-call, and stopping the session would cost the prompt cache. Raising from `off` starts a
recording that already holds the lines spoken so far; audio starts at that moment. Audio
runs at most once per session, so turning it on again after turning it off is refused
(`bad_request`). Outside a live session `recording.set` is a `bad_transition`.

A recorded session is one JSON file holding the profile it used, when it ran, the committed
transcript, the hints with their metrics, the questions with their answers, and the notes
the assistant summarized the call into, so an answer can be checked afterwards against what
the model was actually given. `session.load` answers with the whole file as a `session` event, which is what the console's
review screen reads: every time in it (`t`, `at`) is on the session clock, which is also the
audio's, so a line at `t = 734.2` is at 734.2 s in the audio. `session.export` renders Markdown
from it on demand rather than storing a second copy, and `session.delete` removes it: deleting has to
be as easy as recording. An empty session is not written at all, so an accidental start
does not bury the ones that matter.

The file is written as the call goes, not only when it stops: after every final line and
every ended hint the core rewrites it atomically, so a crash, a Ctrl-C or a power cut
leaves everything up to the last of those. A session that was cut short has no `ended_at`.
Nothing is written at all unless recording is on.

A cancelled hint is recorded too. Afterwards it is useful to see what the thing was about
to say and whether abandoning it was right.

### Audio

With `audio`, both lanes are written beside the JSON file, in `<session_id>.audio/mic.wav`
and `far.wav`: 16 kHz, mono, 16-bit, the format `recordings/<call>/` uses, so the tools in
`bench/` read them as they read a recorded call. Each frame is written at its place on the
session clock, the clock every line's `t` is on, so a second into the file is a second into
the session from where the audio started: the recording's `audio.t0` (0 unless audio was
turned on mid-call; `audio.t1` is where it ended). Gaps longer than 0.1 s, such as a capture
client reconnecting, are kept as silence; shorter arrival jitter is not padded, so the file
may trail the clock by up to that much. The mic lane is written as it arrived, before the
loudspeaker filter. That is about 230 MB per hour of call (arithmetic, not a measurement).

When the disk has less free space than `[session] audio_min_free_mb` (1024 by default), the
audio stops by itself, an `error` with code `history_failed` says so, and the transcript
carries on. A session in which nobody spoke keeps no audio either. `session.delete` removes
a session with its audio; `session.delete_audio` removes only the audio. Neither is allowed
on the session being recorded (`bad_transition`).

A recorded session's audio is served over plain HTTP on the same port:

```
GET /sessions/<session_id>/audio.wav?token=…
```

The answer is one stereo WAV composed on request from the two files, left channel the mic
lane, right channel the far lane (a lane that is shorter or missing is silence), so a
browser plays and seeks a session through one `<audio>` element. The token is required as
on the WebSocket endpoints (`401` without it). Every answer is a `206 Partial Content` of
at most 1 MiB, following the request's `Range` (`bytes=0-` when it has none); browsers ask
for the rest by themselves. A range that cannot be satisfied is a `416`. Nothing else
under `[session] directory` is served.

## Profiles

`profiles` carries labels only; `profile.request` fetches one in full, context included,
for the editor. `profile.save` writes it, creating the profile if the id is new, and the
core answers with a fresh listing — to the saving console first, then to every other one,
since two screens is a normal setup and a stale picker is a trap.

`profile.delete` removes the profile's file and is answered like a save, with a fresh
listing to every console. There is no undo; the console asks twice. Deleting a profile that
does not exist is a `bad_request`.

Each entry of `profiles` carries `chars`, the length of that profile's preamble: the text
prefilled into the model before the conversation. `budget_chars` is how long a profile can
be before long calls start to lose room: `[llm] context_tokens` × 4 characters, less the
question memory (`memory_notes_chars` and `memory_literal_cap_chars`). It is **an estimate**:
four characters per token is a rule of thumb, and the core takes `context_tokens` from the
configuration rather than asking the model server. It is absent when `context_tokens` is not
set (0), and `0` when the question memory alone is larger than the context.

`profile.preview` takes a draft `context` and answers the requesting console with
`preamble`: the exact text the profile would prefill, built by the same code as a real
session and without writing anything. An empty draft previews as an empty string.

A save or a delete is refused for the profile a **live** session was built from. Its context is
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

Notes outlive *Stop*. The core keeps them until the next `session.start` or `notes.clear`,
whether or not the session was recorded, so they can still be read and exported afterwards.
With recording off they live **only in the core's memory**: restarting the core loses them.
A console that connects while no session is live is sent the kept notes, if there are any, as
one `notes` event with the whole list (a console that has none is sent nothing).
`notes.clear` forgets them and is answered with an empty `notes` to every console; during a
live session it is refused with `bad_transition`, since the notes belong to that session.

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

## Models

The console can see which models the core uses and, unless `[server] models_editable =
false`, point it at others without editing `core.toml` or restarting.

```json
{"type":"models","editable":true,"overlay":"active","context_tokens":16384,"profile_budget_chars":29536,"stt":{"backend":"whispercpp","base_url":"http://127.0.0.1:8081","locality":"local","source":"toml"},"llm":{"backend":"openai","base_url":"http://127.0.0.1:8080","model":"local","temperature":0.3,"context_tokens":16384,"api_key_set":false,"locality":"local","source":"overlay"},"assistant":null}
{"type":"models.checked","results":[{"slot":"llm","status":"ok","name":"hints","detail":"http://127.0.0.1:8080 (gemma-4-E2B) answered 'ready' in 0.19 s","locality":"local"}]}
```

A console is greeted with `models` between `profiles` and `state`, and `models.request` asks
for it again. Three slots: `stt` (speech), `llm` (hints) and `assistant` (questions and the
summaries of a long call). `assistant: null` means the hint model does both — one server, one
cache, one prefilled preamble, the arrangement that has been measured. `source` says where a
slot's values come from (`default`, `toml` or `overlay`), and `locality` whether its server is
on this machine's networks (`local`) or not (`remote`). An API key is never sent; `api_key_set`
says whether there is one.

`models.save` sends all three slots. Each is checked field by field: `backend` is
`fake|whisper|whispercpp` for `stt` and `fake|openai` for the others; `base_url` must be
`http(s)://host[:port]` with no path and no credentials; `model` must not be empty;
`temperature` is 0 to 2; `context_tokens` (hint model only) is the context the hint server was
started with, and sizes `profile_budget_chars`. `language` is not accepted: each profile sets
it. An `api_key` left out keeps the one there is, `""` removes it.

Saving is refused during a live session (`bad_transition`): the profile is already prefilled
into the model. Otherwise the core builds the new backends, writes the overlay, and only then
swaps them in, so a failure (`models_failed`) leaves the previous models working. `llm` in
`state` goes back to `unknown`, and every console is sent `models`, `profiles` (the budget may
have changed) and `state`. `models.reset` forgets the overlay and goes back to `core.toml`.

What the console saves goes to an overlay, `$XDG_STATE_HOME/susurro/models.json` by default
(`[server] models_overlay` moves it, or `false` keeps changes only until restart), written
atomically and readable by its owner only, since it may hold an API key. It wins over
`core.toml` for the model settings and nothing else; `core.toml` is never written. `overlay` in
`models` is `none`, `active` or `off`.

!!! warning "A remote endpoint receives the conversation"
    Hints and questions send the transcript and the profile to the model server. An endpoint
    is `local` if its host is loopback, a private range (RFC 1918, link-local, IPv6
    unique-local) or `100.64.0.0/10` (Tailscale), or a name all of whose addresses are; a
    public address, or a name that resolves elsewhere or not at all, is `remote`. Saving a
    remote endpoint without `confirm_remote: true` is refused with `bad_request`, by the core
    and not only by the console, because the token is all it takes to send the command.
    Names are resolved when saving and testing, not again afterwards.

`models.check` tests the models in the background, or a `draft` of any slots, with the same
probes as `susurro-core --check`: a real decode of half a second of silence, a real
completion of "Reply with the single word: ready". No user text is sent, so a draft needs no
confirmation. The answer, `models.checked`, goes to the console that asked, with `ok`, `warn`
or `fail` and the core's own detail per slot. A probe can wait up to a minute for a cold model;
other commands are answered meanwhile. One check runs at a time (another is a `bad_request`),
and it is dropped if the console that asked goes away.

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
| `bad_request` | A profile is missing, invalid, or disagrees with the `session.config` that named it; or a model change is not allowed (not editable here, a remote endpoint without confirmation, a check already running). |
| `llm_unavailable` | The model server did not answer when the session started. Transcription still works; hints will not until it is back. |
| `stt_failed` | A recognition pass raised, or the speech backend would not warm up at `session.start` (the session then stays `configured`). A failed pass leaves the lane up: a transcription hiccup must not become a dead microphone for the rest of a call. |
| `history_failed` | Recording is disabled, or a recorded session is missing or unreadable. |
| `hint_failed` | Generation raised. The matching `hint.end` carries `reason: "error"`. |
| `ask_failed` | Answering a question raised, missed a deadline, or produced nothing. The matching `ask.end` carries `reason: "error"`. |
| `ask_unavailable` | The configured model backend cannot answer questions. Both shipped backends can. |
| `compact_failed` | Summarizing the earlier conversation failed. Sent once until a summary succeeds; it is retried every 30 seconds meanwhile. Questions still work, with less of the call. |
| `models_failed` | The new model settings could not be built, or the overlay could not be written or removed. The previous models stay in use. |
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
