# Setup

For working on the code. To install and run Susurro, start with
[Getting started](../guides/getting-started.md); for which model does what, see
[Models](../guides/models.md).

## Repository layout

```
susurro/
├── core/
│   ├── protocol.py    # messages, framing, validation. No I/O.
│   ├── audio.py       # Opus decoding, one decoder per lane
│   ├── vad.py         # per-lane voice activity; end-of-turn on the far lane
│   │                  # session/ also holds history.py: recording and export
│   ├── server.py      # both WebSocket endpoints + the console as static files
│   ├── main.py        # entry point; backends chosen by configuration
│   ├── check.py       # --check: every configured server and dependency, for real
│   ├── stt/           # recognizer interface, scripted fake, faster-whisper
│   ├── llm/           # generator interface, canned fake, OpenAI-compatible client
│   └── session/       # profiles, preamble assembly, state machine
├── capture/
│   ├── codec.py       # Opus encoding
│   ├── client.py      # one WebSocket per lane
│   ├── main.py
│   └── backends/      # file.py (replay), pulse.py, pipewire.py (never executed)
├── console/           # static web UI, no build step; state.js is pure
├── web/               # source of the new console (Svelte + Tailwind); see below
├── console-next/      # its compiled output, committed
├── tokens/            # colour tokens of the new console, and their contrast report
├── tools/             # check_contrast.py
├── bench/             # M0 harness: metrics.py, report.py, run.py
│   └── results/       # committed measurements, one file per run
├── tests/
│   └── fixtures/profiles/   # synthetic; real ones go in local/, gitignored
├── docs/              # this documentation (page.md + page.es.md)
├── core.toml.example
└── mkdocs.yml
```

## Tooling

Python for core and capture. The speech recognition ecosystem lives in Python, and
fighting that to win a few milliseconds of startup is a bad trade.

The capture client stays Python in v1 as well. Opus encoding of two 16 kHz mono streams
is cheap enough that an N95 will not notice. If measurement says otherwise, the client is
a few hundred lines and rewriting it in Rust is a contained job — which is itself a
reason to keep the protocol boundary clean.

The console is plain HTML, CSS and JavaScript with no build step. It renders a scrolling
list and talks to a WebSocket; a framework would add a toolchain and solve nothing.

## Running the core

```bash
cd susurro
python3 -m venv .venv
.venv/bin/pip install -e ".[core,whisper,openai]"
cp core.toml.example core.toml   # then edit it
.venv/bin/susurro-core --config core.toml
```

It prints the console URL, token included, and the profiles it found.

The core refuses to bind `0.0.0.0` without `--allow-public-bind`. It authenticates with a
shared token in a query parameter, which is enough for a trusted LAN and not enough for
anything else.

### Security model

One shared token, sent in the URL query string over plain `ws://` and `http://`, and passed
to `susurro-capture` on its command line, where other local users can read it. Nothing is
encrypted in transit. That is acceptable for the reference topology (two machines on a LAN
or a tailnet you control) and for nothing else: do not expose the core to an untrusted
network, and do not run it on a machine with untrusted local users. Nothing leaves your
machines, but on a shared network the audio and the hints are readable by anyone on it.

### Backends

Both are selected by configuration rather than by import, which is what lets the same
server run against fakes on a machine with no models and against real ones where they
exist.

| Setting | Values | Notes |
|---|---|---|
| `[stt] backend` | `fake`, `whisper`, `whispercpp` | `fake` replays a script and needs no model. `whispercpp` talks to a whisper.cpp `whisper-server` at `[stt] base_url`, so the model can run on another machine and nothing is downloaded. |
| `[session] record` | `false`, `true` | Off by default. When on, sessions are written to `[session] directory`. |
| `[session] record_audio` | `false`, `true` | With `record`, also keep both lanes' audio, on the session clock (about 230 MB per hour). |
| `[session] record_from_console` | `true`, `false` | The console may choose, per session, off / transcript / audio, and lower it mid-call. `false`: the configuration decides alone. |
| `[session] audio_min_free_mb` | `1024` | Audio stops by itself below this much free disk; the transcript carries on. |
| `[vad] backend` | `silero`, `energy`, `off` | `off` leaves hints manual. |
| `[llm] backend` | `fake`, `openai` | `openai` means any OpenAI-compatible server — `llama.cpp`, Ollama, vLLM, LM Studio. |
| `[assistant]` | absent, or `[llm]`'s keys | Typed questions and their notes. Absent, the `[llm]` model does both. Present, it starts from `[llm]` and overrides what it sets. |
| `[capture] local` | `true`, `false` | On by default where PulseAudio answers: the core captures this machine's devices and the console picks them. `mic`/`far` name a source to open at start; `far = "auto"` follows the browser's sink. |
| `[capture] remember` | `true`, a path, `false` | What the console picks per lane is kept across restarts, in `~/.local/state/susurro/devices.json` by default. A `mic`/`far` in `[capture]` wins over it. |

Install only what you use: `.[core]` alone gives you the fakes, which is enough to work on
the console, the protocol or the capture client.

### Replaying a recorded call

Every fake here is kinder than a call. A call has two lanes speaking at once, one leaking into
the other's microphone, a model server that slows down for reasons nobody is watching, and no
pause button. `bench.replay_call` feeds two recorded lanes (`mic.wav` and `far.wav`, 16 kHz
mono) through the real routing, voice activity detection and recognizer at real-time pace and
reports how late the finals arrive, the word error rate against a script, and whether the key
terms came through:

```bash
.venv/bin/python -m bench.replay_call recordings/call1 --start 150 --end 300 \
    --script bench/fixtures/call_script_es.json --profile es-business-industrial
```

`--extra-latency 1.0` adds a second to every model request, to see how the pipeline behaves on
a slow server; `--max-lag 1e9` turns partial shedding off to compare. Scoring aligns each
scripted sentence on its own, so words said off-script cost nothing. It never overwrites an
existing `--out` file. The audio of a real call is private: keep it out of the repository.

## Running the capture client

```bash
.venv/bin/susurro-capture \
  --core ws://mac-mini.local:8723 \
  --token "$SUSURRO_TOKEN" \
  --mic default \
  --far @DEFAULT_MONITOR@
```

The client reconnects when a lane drops — a core restart or a Wi-Fi blip should not end a
session, and nobody watches the capture terminal during a meeting, so a client that exits
quietly looks exactly like one that is working. A refused lane or a bad token is **not**
retried: that is a configuration mistake, and retrying would bury the message saying so.
A device that ends or fails (a Bluetooth headset dropping, the audio server restarting) is
reopened by the same name, with a warning on every attempt and a growing delay; a replayed
file that ends still ends its lane. `--no-reconnect` turns all of it off.

When the link cannot keep up, the oldest queued frame is dropped rather than blocking the
capture thread. The device keeps producing regardless, so stalling loses the same audio
anyway — silently, later, and in a burst. The count is logged at the end of the lane.

The backend is selected from the platform. On Linux, `--backend auto` (the default) uses
PulseAudio, or PipeWire's PulseAudio layer, when `pactl` answers, and native PipeWire
otherwise; `--backend pulse|pipewire` forces one. `--far` takes a source name on Linux
(`@DEFAULT_MONITOR@` is the monitor of the default sink); `--list-devices` lists them.
There is no macOS backend.

A monitor of an idle sink produces no data at all, so the PulseAudio backend pads a quiet
lane with silence at clock pace. Without it the detector never sees the pause that ends a
turn.

With no audio devices to hand — a container, a remote box, CI — replay a pair of WAV files
instead. They must be 16 kHz mono 16-bit:

```bash
.venv/bin/susurro-capture \
  --core ws://localhost:8723 --token "$SUSURRO_TOKEN" \
  --replay-mic me.wav --replay-far them.wav
```

Replay is paced in real time by default, so the core sees the same arrival pattern it
would see from a device. `--speed 0` replays as fast as the core accepts, which is what
the tests use.

## Opening the console

`http://mac-mini.local:8723/?token=…` from the phone or second screen. The core serves the
console from the same port as the WebSocket endpoints, so there is one address to remember.

The console asks the core which profiles exist and offers them in a picker, so the only
parameter you actually need is the token. The rest preselect a session, which is useful for
a bookmark straight into the right one:

| Parameter | Meaning |
|---|---|
| `token` | The core's shared token. Required. |
| `profile` | Profile id to configure on **Start**. |
| `language` | `en` or `es`. Must match the profile. |
| `mode` | `conversational`, `technical` or `business`. |

**Space** requests a hint — the largest target on any keyboard, and the one you can hit
without looking down.

A **latency** indicator appears once hints have been measured: the median time to first
token over the last few, green under a second and amber over it. That threshold is M2's
gate, and watching it during a call is the only way to know a session is inside the budget
rather than finding out afterwards that every hint arrived too late to read.

**History** lists recorded sessions, shows a transcript as Markdown, and downloads or
deletes one. Deleting takes two clicks: it cannot be undone, and a dialog would be heavier
than the decision deserves. A session recorded with its audio lists its size and opens with
a player. The selector next to **Start** chooses what the next session records (off,
transcript, audio); during the call it shows what is being written and can lower it without
stopping. While a session is being recorded, a red indicator sits in the header saying so
("● recording" or "● recording audio") — the one thing a user must not have to go looking
for.

### The new console (in progress)

A new console is being built in `web/` (Svelte 5, Tailwind 4, TypeScript), replacing the
static one phase by phase. It is built to `console-next/`, which is **committed**, so that
running Susurro never needs Node. Today it covers the live call (hint, transcript, notes,
questions), Home (profile, record level, start, the notes of the last session), Profiles
(create, edit, duplicate, delete, with the size of what the model reads first), Sessions
(the list, and a review with the audio, a timeline, the transcript following the audio,
notes, search and export) and Audio. The previous console stays the one the core serves by
default. To try the new one:

```bash
.venv/bin/susurro-core --config core.toml --console-dir console-next
```

To change it: Node of the major version in `.nvmrc`, then `cd web && npm ci`, and
`npm run dev` (a dev server that proxies the WebSocket to a core on port 8723; open
`http://localhost:5173/?token=…`), `npm run check`, `npm test`, and `npm run build` to
rewrite `console-next/`. CI fails if the committed build differs from what the source
produces.

## Contributing

The project is AGPL-3.0 and public from the first commit. The most useful contributions
early are benchmark results from hardware other than the reference Mac mini — the design
is built around one machine's numbers, and knowing where it breaks on other hardware is
worth more than features.
