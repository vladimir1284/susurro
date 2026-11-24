# Getting started

Setting up Susurro end to end: one machine running the models, one capturing audio, and a
phone or second screen showing the hints.

Read [Hardware](../hardware.md) first if you are not sure your machine can run this. The
short version: Apple Silicon with 16 GB, or an x86 box with 8 GB of VRAM. Below that, the
speech model and the language model will not both stay resident.

!!! warning "Measured on one machine"
    These instructions work. Whether they work *fast enough* has been measured on one
    machine, the reference Mac mini, with the models in [Models](models.md). On anything
    else, if hints arrive too late to use, that is the thing to measure before changing
    anything else.

## 1. Try it without any models

Do this first, even if you have the hardware. It takes two minutes, it proves the plumbing
works, and it means a later problem is a model problem rather than a mystery.

You need Python 3.11 or newer and the Opus library, which the audio decoder binds to:
`sudo apt-get install libopus0` on Debian or Ubuntu, `brew install opus` on macOS.

```bash
git clone https://github.com/vladimir1284/susurro
cd susurro
python3 -m venv .venv
.venv/bin/pip install -e ".[core]"
.venv/bin/susurro-core
```

It prints a console URL with a token in it. Open that on the same machine.

There are no profiles yet, so **Start** is disabled. Press **New**, give it a label and
some background text, and press **Save**. Start is now available.

Press **Start**, then **Hint**. Canned text appears. Nothing was transcribed and nothing
was generated — the core ships a scripted recognizer and a canned hint generator so the
console, the protocol and the capture client can be worked on without models. That is the
whole system apart from the two expensive pieces.

## 2. Install the models

```bash
.venv/bin/pip install -e ".[core,whisper,openai,vad]"
.venv/bin/pip install --no-deps silero-vad
```

The last line is separate on purpose. `silero-vad` declares a dependency on torch, and
only the 2 MB ONNX file it ships is used, so installing torch for it would be absurd.

**Already running whisper.cpp?** You do not need `faster-whisper` at all, and nothing is
downloaded. Start `whisper-server -m <ggml model> -l <language> --port 8081` wherever the model
lives and point the core at it:

```toml
[stt]
backend = "whispercpp"
base_url = "http://127.0.0.1:8081"
```

The core keeps working if that machine is across the network; tunnel the port rather than
exposing it, since `whisper-server` has no authentication.

Then start a language model server. Either of these speaks the API Susurro expects:

```bash
llama-server -m <model>.gguf -c 16384 --port 8080 --reasoning off     # llama.cpp
mlx_lm.server --model <repo> --port 8080             # MLX, Apple Silicon
```

Which model, with which flags, is in [Models](models.md): the measured setup is
gemma-4-E2B under `llama-server`, and `--reasoning off` is not optional. An 8B model at
4-bit quantization is the ceiling on a 16 GB machine — see
[Inference](../architecture/inference.md#the-binding-constraint-is-memory) for why.

## 3. Configure the core

```bash
cp core.toml.example core.toml
python3 -c "import secrets; print(secrets.token_urlsafe(16))"   # a token
```

Edit `core.toml`: set the token, set `[stt] backend` (`"whisper"`, or `"whispercpp"` with
its `base_url`) and `[llm] backend = "openai"`, and check `[llm] base_url` matches the
server you started.

To open the console on a phone, set `[server] host` to this machine's address on your LAN
(`hostname -I` on Linux, `ipconfig getifaddr en0` on macOS). The default, `127.0.0.1`,
only answers this machine.

Set `[stt] language` to the language you will actually be speaking. A session is in one
language from start to finish — see [Audio pipeline](../architecture/audio.md#one-language-per-session).

Leave `[session] record = false` unless you want transcripts written to disk. It is off by
default deliberately.

Then check that everything it names is there, and start it:

```bash
.venv/bin/susurro-core --config core.toml --check
.venv/bin/susurro-core --config core.toml
```

`--check` talks to each model server for real and prints one line per dependency; it exits
non-zero if a session would not work. [Models](models.md#check-before-a-call) shows what a
good run looks like.

With `[stt] backend = "whisper"`, the first run downloads the speech model, which takes a few minutes. It happens when you
press **Start**, and the console shows the session as loading until it finishes — that is
normal, not a hang.

## 4. Capture audio

On the machine hosting the meeting — **not** the one running the models, if you can avoid
it. 16 GB is enough for the models or for a video call, not comfortably for both.

=== "Linux"

    ```bash
    .venv/bin/susurro-capture --list-devices
    .venv/bin/susurro-capture \
      --core ws://<core-host>:8723 --token "$SUSURRO_TOKEN" \
      --mic <your microphone node> \
      --far <the monitor of your output sink>
    ```

    The `far` lane is the **monitor** of the sink your meeting app plays through. That is
    the stream carrying everyone else's voice.

=== "macOS"

    Not supported: there is no macOS capture backend yet. Run the capture client on a
    Linux machine, or use the replay mode below.

=== "No audio devices"

    ```bash
    .venv/bin/susurro-capture \
      --core ws://localhost:8723 --token "$SUSURRO_TOKEN" \
      --replay-mic me.wav --replay-far them.wav
    ```

    16 kHz mono 16-bit WAV. Useful for testing, for machines with no sound hardware, and
    for reproducing a transcription problem against the same audio twice.

The console's `mic` and `far` indicators turn green as each lane connects.

## 5. Open the console somewhere else

`http://<core-host>:8723/?token=…` on a phone or a second monitor.

Somewhere else is the point. Hints on the screen you are sharing are visible to everyone
in the call.

Pick a profile, press **Start**, and talk. Transcription appears in two lanes. A hint
starts writing on its own when the other party stops talking, or immediately when you
press **Space**.

## Every time after that

Once it is set up, a call is five steps, in this order:

1. Start the model servers, if they are not running (the commands in
   [Models](models.md#the-measured-setup)). If they live on another machine, open the
   tunnel to them.
2. `.venv/bin/susurro-core --config core.toml --check`. Fix any `FAIL` before going on;
   this is the moment it is cheap.
3. `.venv/bin/susurro-core --config core.toml`.
4. Start the capture client on the machine hosting the meeting.
5. Open the console on the phone, pick the profile, press **Start**. Both lanes should be
   green before the call begins.

`Ctrl-C` stops the core and the capture client. The model servers can stay up between calls.

## When it does not work

| Symptom | Likely cause |
|---|---|
| Console will not connect | Token mismatch, or the core bound to loopback and you are on another machine. It refuses `0.0.0.0` without `--allow-public-bind`. |
| A lane never turns green | The capture client exited, or is retrying. Run it in the foreground and read its log. |
| The console header says `no model server` | The core started a session and the model server did not answer. Transcription works; hints will not until it is back. |
| The console header says `loading speech model…` | First run, downloading weights. Minutes, then it goes away. |
| The console header says `reconnecting…` | The core is unreachable. Every control is disabled until the socket is back. |
| `lane_busy` | Something is already connected on that lane — usually a capture client you forgot to stop. |
| Transcript is empty but lanes are up | Wrong `far` device: you are capturing silence. `--list-devices` and try the other monitor. |
| Transcript lags behind, or the core logs `lane … is Ns behind real time` | The speech model is slower than real time at the moment. The core already drops partials to keep the finals current, so what you see is sparser partials, not a growing delay. If it persists, try a smaller model and run the benchmark. A model server that shares its machine with something heavy can be several times slower than it was an hour earlier; check what else is running there. |
| `stt_failed` with `timed out` | A request to the speech server took longer than 30 s: it was overloaded or stuck. Check the server's own log. |
| The `mic` lane transcribes the other party's words | Speakers: the microphone hears them. Use headphones. If you cannot, expect short garbled lines on the `mic` lane while they talk, and sometimes "thanks for watching"-style filler; the core discards transcriptions that could not have been spoken, but not these. |
| Every hint fails with `finished without any content` | The model is thinking before it answers, and all its tokens go there. Restart `llama-server` with `--reasoning off`; `--check` says so. |
| Hints take many seconds | Almost certainly prefill. See [Inference](../architecture/inference.md#prompt-cache-is-a-requirement-not-an-optimization). |
| Hints are in the wrong language | The profile's language, not the core's. A session takes it from the profile. |
| No hint when the other party stops | `[vad] backend = "off"`, or `silero-vad` is not installed and the energy fallback is not hearing them. |

## What this does not do

Susurro will not hide itself from screen sharing, evade proctoring software, or avoid
detection. The console runs on a second device because hints should not be in your screen
share — a consequence of the design, not a stealth feature.
