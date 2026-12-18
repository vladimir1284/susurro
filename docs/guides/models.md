# Models

Which model does which job, how each is configured, and the exact commands for the setup
that has been measured. Read this before choosing a model of your own: two of the ways a
working setup breaks — a model that thinks before answering, and a context too small for
the call — produce no error anywhere.

## One model per task

| Task | Section in `core.toml` | Where it runs | Measured setup |
|---|---|---|---|
| Speech to text, both lanes | `[stt]` | in the core (`whisper`) or a `whisper-server` (`whispercpp`) | whisper.cpp, `ggml-small.bin` |
| Voice activity, end of turn | `[vad]` | in the core | Silero VAD (2 MB ONNX, one CPU thread) |
| Hints | `[llm]` | an OpenAI-compatible server | llama.cpp, gemma-4-E2B-it Q4 |
| Typed questions | `[assistant]`, else `[llm]` | the same server unless configured | the hint model |
| Notes on a long call (summaries) | `[assistant]`, else `[llm]` | the same server unless configured | the hint model |

"Measured" means on one machine, the reference Mac mini M4 with 16 GB, and the results are
in `bench/results/`. Nothing on this page has been measured on other hardware. A different
machine, a different model or a different quantization is a new measurement, not a
substitution.

## The measured setup

Two servers on the model machine, the core wherever is convenient.

```bash
# Speech: whisper.cpp
whisper-server -m models/ggml-small.bin -l es --host 127.0.0.1 --port 8081

# Hints, questions and notes: llama.cpp
llama-server -m gemma-4-E2B-it-qat-UD-Q4_K_XL.gguf \
  --gpu-layers 99 --flash-attn on \
  --ctx-size 16384 --cache-type-k q8_0 --cache-type-v q8_0 \
  --parallel 1 --threads 4 --jinja --reasoning off \
  --host 127.0.0.1 --port 8080
```

```toml
[stt]
backend = "whispercpp"
base_url = "http://127.0.0.1:8081"

[vad]
backend = "silero"

[llm]
backend = "openai"
base_url = "http://127.0.0.1:8080"
```

Why each `llama-server` flag that matters is there:

| Flag | Why |
|---|---|
| `--reasoning off` | **Required for any model that can think.** With thinking on, every token goes to `reasoning_content`, `content` stays empty, and each hint "completes" with no text. This happened to 108 hints in a row before anyone noticed. `susurro-core --check` catches it. |
| `--ctx-size 16384` | The question memory (`memory_*` in `[llm]`) is sized for it. With 8192, set `memory_notes_chars = 12000`. Below that, long calls lose their start sooner. |
| `--parallel 1` | One slot: the preamble prefilled at session start stays in the one cache every request reuses. Hints, questions and summaries take turns; the core never runs a summary while a hint is in flight. |
| `--cache-type-k/v q8_0` | About half the cache memory of the f16 default. |
| `--jinja` | Uses the chat template shipped in the model file, so system and user messages reach the model the way it was trained on them. |
| `--host 127.0.0.1` | Neither server has authentication. Reach them over an ssh tunnel (below), not by binding them to the LAN. |

The whisper-server `-l` is only a default: the core sends each session's language with every
request, taken from the profile.

**Why these models.** gemma-4-E2B and LFM2.5-1.2B both met the M0 gate on the reference Mac
(warm time to first token 0.13 s and 0.40 s); LFM2 2.6B did not ([Roadmap](../roadmap.md#m0-benchmark)).
On four replayed calls gemma was faster to first token in three, with the same word error
and cancel rate. That is thin evidence — hint quality was never rated blind — so treat gemma as the
default with measurements behind it, not as a proven winner. LFM2.5-1.2B is the fallback for
a machine with less memory. For speech, `small` with the profile's vocabulary prompt was
kept over Parakeet, which was tried and takes no vocabulary prompt; its streaming output
was worse than re-decoding.

## The models in the core instead of a server

`[stt] backend = "whisper"` runs faster-whisper inside the core: no second server, but the
weights download from Hugging Face the first time a session starts, and the core must run
on the machine with the compute. Unset, `model` follows each profile's language:
`small.en` for English, `large-v3-turbo` for Spanish (`core/stt/whisper.py`). Neither has
been timed on the reference Mac; whisper.cpp is the measured path. `device` and
`compute_type = "int8"` pass straight to faster-whisper.

## Using another model

Any server that speaks `POST /v1/chat/completions` with streaming works: llama.cpp, Ollama,
vLLM, LM Studio, `mlx_lm.server`. Before trusting a model, check three things:

1. **It answers without thinking first.** Turn thinking off in the server, or pick the
   model's non-thinking variant. `--check` fails if it does not.
2. **Its context is at least 16k tokens**, or the `memory_*` sizes are lowered to match.
   Some servers start with a much smaller default and cut the prompt without saying so;
   set the context explicitly.
3. **It is fast enough.** A hint is useful only if its first words arrive within about a
   second. Measure with the benchmark before a real call:

   ```bash
   .venv/bin/susurro-bench --label <name> --audio <30 s of speech>.wav \
     --stt-url http://127.0.0.1:8081      # omit to time faster-whisper in-process
   .venv/bin/python -m bench.ask_eval --help   # questions over a long call
   ```

`[llm] model` is the name sent in each request. llama.cpp ignores it; Ollama and vLLM
route by it, so there it must be the model's name. `api_key` is sent as a bearer token if
set.

## A separate model for questions

Questions and summaries are not read at a glance, so they could use a bigger, slower model
than hints. Add an `[assistant]` section; it starts from `[llm]` and overrides what it
names:

```toml
[assistant]
base_url = "http://127.0.0.1:8082"
model = "local"
```

The core prefills the same preamble on both servers when a session starts. The costs: a
second model in memory, which on 16 GB leaves little room for the first; and nothing about
it has been measured. Without the section, one model does everything, which is the setup
the numbers on this page come from.

## Models on another machine

The reference setup runs the core on a Linux laptop and both model servers on the Mac,
bound to `127.0.0.1` there, reached through an ssh tunnel:

```bash
ssh -f -N -L 8080:127.0.0.1:8080 -L 8081:127.0.0.1:8081 user@model-machine
```

The core's `base_url`s then stay `127.0.0.1`. A Mac that goes to sleep stalls every request
for seconds at a time; keep it awake (`sudo pmset -a sleep 0`, see [Hardware](../hardware.md)).

## Models saved from the console

The console's **Models** screen shows the three slots — Speech, Hints, Questions &
summaries — with where each one runs and whether it answered. **Test models** (there and on
Home) runs the same probes as `--check` below. **Connect** or **Edit** on a slot: where it
runs, its address (shortcuts for the usual ports of llama.cpp, Ollama, LM Studio and vLLM;
nothing scans the network), **Test connection**, **Save**. Questions use the hint model
unless you untick *Use the same model as hints*. The console does not start or stop model
servers, download models or set server flags such as `--reasoning off`: it says what to fix
on the server when a test fails. **Equivalent core.toml** shows the same settings as text.

The console can change the models without editing this file or restarting the core
(not during a call: the profile is already loaded in the model). What it saves goes to
`$XDG_STATE_HOME/susurro/models.json` — `~/.local/state/susurro/models.json` on most
systems — and overrides `core.toml` for the model settings, nothing else:

```
command line  >  models.json (the console)  >  core.toml  >  defaults
```

`core.toml` is never written, so its comments survive. Deleting `models.json`, or
**Reset** in the console, goes back to it. In `[server]`, `models_overlay` moves the file
(`false` keeps the console's changes only until restart) and `models_editable = false`
makes the models read-only from the console. The file may hold an API key, so it is
readable by its owner only, and the key is never shown again.

!!! warning "A model outside your network receives the conversation"
    The model server is sent the transcript and the profile. The console can save an
    address outside this machine's networks (loopback, private ranges, Tailscale) only after
    an explicit confirmation, and while one is in use the core logs it. See
    [Protocol](../architecture/protocol.md#models) for how an address is classified.

`--check` reads `models.json` too, so it checks what the core will actually use.

## Check before a call

```bash
.venv/bin/susurro-core --config core.toml --check
```

Each line is one dependency, tested for real: a decode on the speech server, a completion
on each language model server, the Silero model loaded, `libopus` loaded, the profiles
parsed.

```
  ok  opus       libopus loads
  ok  token      set
  ok  profiles   2 in profiles: en-technical-backend, es-business-industrial
  ok  speech     whisper.cpp at http://127.0.0.1:8081 decoded 0.5 s in 0.42 s
  ok  voice      silero loads
  ok  hints      http://127.0.0.1:8080 (gemma-4-E2B-it-qat-UD-Q4_K_XL.gguf) answered 'ready' in 0.19 s
  ok  questions  answered by the hint model
  ok  recording  off
```

`FAIL` means a session would not work as configured, and the exit status is 1. `warn`
means it would work, differently from what was probably meant — a fake backend, Silero
missing, a loopback bind that a phone cannot reach.
