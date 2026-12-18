// Pure view model for the console.
//
// Every protocol event goes through `apply`, which returns a new state. No DOM,
// no WebSocket, no timers: the behaviour that is easy to get wrong (a partial
// that must be replaced rather than appended, a cancelled hint that must vanish
// rather than linger) is testable without a browser.
//
// Port of the previous `console/state.js`, with two changes from the redesign
// spec (04-consola-en-vivo): a final already shown is not added twice (F12),
// and notes survive the end of a session until the next one starts (D7).

import type {
  AppEvent, DeviceLane, DeviceSource, Lane, Level, Probe, ProfileEntry,
  ProfileFull, RecordLevel, SessionEntry,
} from "./protocol";
import { fromEvent, type CheckResult, type ModelsInfo } from "./models";
import type { Recording } from "./review";

export interface Line { lane: Lane; text: string; t: number; seq: number }
export interface Partial_ { text: string; t: number }
export interface Hint {
  id: string; trigger: string; mode: string; text: string; done: boolean;
  failed?: boolean; tokens?: number; ttft_ms?: number | null;
}
export interface Ask {
  id: string; question: string; text: string; done: boolean;
  reason?: string; failed?: boolean; cancelled?: boolean; ttft_ms?: number | null;
}
export interface Note { id: string; text: string; t: number }
export interface Context { notes: number; literalLines: number; compacting: boolean; omitted: boolean }
export interface Devices {
  sources: DeviceSource[];
  lanes: Partial<Record<Lane, DeviceLane>>;
  recommended: Partial<Record<Lane, { source: string; reason: string }>>;
  probe: Probe | null;
}

export interface State {
  // Whether the socket is up. Without this the console looks the same
  // disconnected as connected: the last state stays on screen, the controls stay
  // enabled, and a press does nothing with no explanation.
  connected: boolean;
  // The core closed the socket over the token (1008): retrying will not help.
  refused: boolean;
  session: string;
  // What the core will load, so the console can offer a choice.
  profiles: ProfileEntry[];
  // How long a profile can be before long calls lose room: the core's estimate
  // from the declared context. Null when the core was not told the context.
  budgetChars: number | null;
  lanes: Record<Lane, string>;
  // Mic sound quieter than this many times the far lane is taken for the
  // speakers and silenced. 0 is off. Null until the core reports it.
  bleedRatio: number | null;
  // Whether a hint starts by itself when the other party stops talking.
  hintsAuto: boolean | null;
  stt: string;
  llm: string;
  // Committed transcript, oldest first. Never revised.
  lines: Line[];
  // One open partial per lane, or null. Replaced on every recognizer pass.
  partials: Record<Lane, Partial_ | null>;
  hint: Hint | null;
  // Questions typed into the console and their answers, oldest first. Unlike
  // hints, a cancelled or failed answer stays: it was asked for on purpose.
  asks: Ask[];
  // Notes typed during the call, oldest first, with t on the transcript's clock.
  notes: Note[];
  // What a question would be given right now, as the core reports it.
  context: Context | null;
  // The profile open in the editor, or null. Held apart from `profiles`, which
  // carries labels only.
  editing: ProfileFull | null;
  saved: unknown;
  // The last exact preamble the core built for a draft (`profile.preview`).
  preamble: { chars: number; text: string } | null;
  // The last few measured times to first token. The median of a handful says
  // whether a call is inside the latency budget; one number swings too much.
  latencies: number[];
  // `recording`: the configuration records sessions by default. `recordLevel`:
  // what the live session writes right now. `recordDefault` and
  // `recordFromConsole`: the level a session gets unless chosen, and whether the
  // console may choose.
  recording: boolean;
  recordLevel: RecordLevel;
  recordDefault: RecordLevel;
  recordFromConsole: boolean;
  sessions: SessionEntry[];
  // Space used by recorded sessions and free on that disk, from `sessions`.
  disk: { usedBytes: number; freeBytes: number } | null;
  // The session opened for review, once `session.load` is answered.
  review: Recording | null;
  // Audio sources the core captures itself, and what each lane uses. Null when
  // the core does not capture devices (lanes then come from susurro-capture).
  devices: Devices | null;
  // Latest level per source, replaced, not merged, ten times a second: a source
  // that stopped being metered must not keep its last bar.
  levels: Record<string, Level>;
  export: { sessionId: string; markdown: string } | null;
  // The models the core uses (the Models screen), and what the last test found.
  models: ModelsInfo | null;
  checks: CheckResult[] | null;
  errors: { code: string; detail: string }[];
}

export function initial(): State {
  return {
    connected: false,
    refused: false,
    session: "idle",
    profiles: [],
    budgetChars: null,
    lanes: { mic: "down", far: "down" },
    bleedRatio: null,
    hintsAuto: null,
    stt: "ready",
    llm: "unknown",
    lines: [],
    partials: { mic: null, far: null },
    hint: null,
    asks: [],
    notes: [],
    context: null,
    editing: null,
    saved: null,
    preamble: null,
    latencies: [],
    recording: false,
    recordLevel: "off",
    recordDefault: "off",
    recordFromConsole: false,
    sessions: [],
    disk: null,
    review: null,
    devices: null,
    levels: {},
    export: null,
    models: null,
    checks: null,
    errors: [],
  };
}

// The values the console steps through. Coarse on purpose: it is changed
// mid-call by someone watching the far voice appear in their own lane, and each
// press has to make a difference they can see. 8 is the most the core accepts.
export const BLEED_STEPS: readonly number[] = Object.freeze([0, 1, 1.5, 2, 3, 4, 6, 8]);

// The next step up (direction 1) or down (-1) from the current ratio, which may
// sit between steps when it came from the core's configuration.
export function bleedStep(current: number | null, direction: 1 | -1): number {
  const value = current ?? 0;
  if (direction > 0) {
    return BLEED_STEPS.find((step) => step > value) ?? BLEED_STEPS[BLEED_STEPS.length - 1];
  }
  return [...BLEED_STEPS].reverse().find((step) => step < value) ?? 0;
}

// Questions kept on screen. A long call can have many; the oldest scroll away
// here, but stay in the recording.
const MAX_ASKS = 30;

const isQuiet = (session: string) => session === "idle" || session === "configured";

function pushLatency(latencies: number[], ttft: number | null | undefined): number[] {
  return ttft != null ? [...latencies, ttft].slice(-9) : latencies;
}

function updateAsk(state: State, id: string, change: (ask: Ask) => Ask): State {
  if (!state.asks.some((ask) => ask.id === id)) return state;
  return { ...state, asks: state.asks.map((ask) => (ask.id === id ? change(ask) : ask)) };
}

export function apply(state: State, event: AppEvent): State {
  switch (event.type) {
    case "connection":
      if (event.connected) {
        // The core sends the whole live session again right after a connection
        // (finals, the live hint, the question thread, notes), or the notes it
        // still holds when none is live. So what was held is dropped: across a
        // disconnect the session may have stopped, started again (seq restarts,
        // so the lane + seq check would hide the new lines), or the core may
        // have restarted and forgotten the notes.
        return {
          ...state,
          connected: true,
          refused: false,
          lines: [],
          partials: { mic: null, far: null },
          hint: null,
          asks: [],
          notes: [],
          context: null,
          levels: {},
        };
      }
      // While down, nothing that was in progress can be trusted to finish: an
      // open partial or a hint still being written would stay frozen. What was
      // said stays on screen until the core answers again.
      return {
        ...state,
        connected: false,
        refused: Boolean(event.refused),
        partials: { mic: null, far: null },
        hint: state.hint && !state.hint.done ? null : state.hint,
        levels: {},
      };

    case "state": {
      // Leaving a live session clears what was said. The transcript belongs to
      // the session, and showing the last one behind the next is worse than
      // showing nothing. Notes are the exception (D7): they outlive Stop so they
      // can be exported, and are cleared when a new session goes live.
      const quiet = isQuiet(event.session);
      const entersLive = event.session === "live" && isQuiet(state.session);
      return {
        ...state,
        session: event.session,
        lanes: { ...event.lanes },
        bleedRatio: event.bleed_ratio ?? state.bleedRatio,
        hintsAuto: event.hints_auto ?? state.hintsAuto,
        recordLevel: event.recording ?? state.recordLevel,
        stt: event.stt,
        llm: event.llm,
        ...(quiet
          ? { lines: [], partials: { mic: null, far: null }, hint: null, asks: [], context: null }
          : {}),
        ...(entersLive ? { notes: [] } : {}),
      };
    }

    case "profiles":
      return { ...state, profiles: event.profiles, budgetChars: event.budget_chars ?? null };

    case "preamble":
      return { ...state, preamble: { chars: event.chars, text: event.text } };

    case "models":
      return { ...state, models: fromEvent(event) };

    case "models.checked":
      return { ...state, checks: event.results };

    case "sessions":
      return {
        ...state,
        recording: event.recording,
        recordDefault: event.record?.default ?? state.recordDefault,
        recordFromConsole: event.record?.from_console ?? state.recordFromConsole,
        sessions: event.sessions,
        disk: event.disk ? { usedBytes: event.disk.used_bytes, freeBytes: event.disk.free_bytes } : state.disk,
        // A deleted session is no longer open.
        review: state.review && event.sessions.some((s) => s.session_id === state.review?.session_id)
          ? state.review : null,
      };

    case "session":
      return { ...state, review: event.session };

    case "export":
      return { ...state, export: { sessionId: event.session_id, markdown: event.markdown } };

    case "profile":
      return { ...state, editing: event.profile, saved: null };

    case "transcript.partial":
      return {
        ...state,
        partials: { ...state.partials, [event.lane]: { text: event.text, t: event.t } },
      };

    case "transcript.final": {
      // A console that reconnects without reloading is sent every final again
      // (F12). `seq` counts per lane, so the key is lane + seq. The partial is
      // still cleared: the utterance it belonged to is over either way.
      const seen = state.lines.some((l) => l.lane === event.lane && l.seq === event.seq);
      return {
        ...state,
        lines: seen
          ? state.lines
          : [...state.lines, { lane: event.lane, text: event.text, t: event.t, seq: event.seq }],
        // The final supersedes the partial on its own lane only. The other lane
        // may still have an utterance open.
        partials: { ...state.partials, [event.lane]: null },
      };
    }

    case "hint.start":
      return {
        ...state,
        hint: { id: event.hint_id, trigger: event.trigger, mode: event.mode, text: "", done: false },
      };

    case "hint.delta":
      // A delta for a superseded hint is discarded rather than appended. Two
      // generations can overlap when a speculative hint is cancelled late.
      if (!state.hint || state.hint.id !== event.hint_id) return state;
      return { ...state, hint: { ...state.hint, text: state.hint.text + event.text } };

    case "hint.end":
      if (!state.hint || state.hint.id !== event.hint_id) return state;
      // A cancelled hint is removed, not greyed out: it was generated for a
      // question the other party has already moved on from. Its latency still
      // counts, since the model was measured either way.
      if (event.reason === "cancelled") {
        return { ...state, latencies: pushLatency(state.latencies, event.ttft_ms), hint: null };
      }
      return {
        ...state,
        latencies: pushLatency(state.latencies, event.ttft_ms),
        hint: {
          ...state.hint,
          done: true,
          failed: event.reason === "error",
          tokens: event.tokens,
          ttft_ms: event.ttft_ms,
        },
      };

    case "ask.start": {
      // A console that reconnects is sent the whole thread again; a question it
      // already has is replaced, not shown twice.
      const fresh: Ask = { id: event.ask_id, question: event.question, text: "", done: false };
      const others = state.asks.filter((ask) => ask.id !== event.ask_id);
      return { ...state, asks: [...others, fresh].slice(-MAX_ASKS) };
    }

    case "ask.delta":
      return updateAsk(state, event.ask_id, (ask) => ({ ...ask, text: ask.text + event.text }));

    case "ask.end":
      return updateAsk(state, event.ask_id, (ask) => ({
        ...ask,
        done: true,
        reason: event.reason,
        failed: event.reason === "error",
        cancelled: event.reason === "cancelled",
        ttft_ms: event.ttft_ms,
      }));

    case "note":
      // A console that reconnects is sent every note again.
      if (state.notes.some((note) => note.id === event.note_id)) return state;
      return {
        ...state,
        notes: [...state.notes, { id: event.note_id, text: event.text, t: event.t }],
      };

    case "notes":
      // The core's list is the truth: replaces whatever was held, so a clear
      // from another console empties this one too.
      return {
        ...state,
        notes: event.notes.map((n) => ({ id: n.note_id, text: n.text, t: n.t })),
      };

    case "devices":
      return {
        ...state,
        devices: {
          sources: event.sources,
          lanes: event.lanes,
          recommended: event.recommended,
          probe: event.probe ?? null,
        },
      };

    case "levels":
      return { ...state, levels: event.levels };

    case "context":
      return {
        ...state,
        context: {
          notes: event.notes,
          literalLines: event.literal_lines,
          compacting: event.compacting,
          omitted: event.omitted,
        },
      };

    case "error":
      return {
        ...state,
        errors: [...state.errors, { code: event.code, detail: event.detail }].slice(-5),
      };

    default:
      // A newer core may send events this console does not know yet.
      return state;
  }
}

export function pendingAsk(state: State): Ask | null {
  const last = state.asks.at(-1);
  return last && !last.done ? last : null;
}

export type Row = { kind: "note"; note: Note } | { kind: "line"; line: Line };

// Transcript lines and notes in one list. Lines keep the order they arrived in
// (finals of the two lanes do not arrive in time order, and reordering them
// under the reader would be worse); each note goes after the last line that
// started no later than it was typed.
export function timeline(state: Pick<State, "lines" | "notes">): Row[] {
  const after = new Map<number, Note[]>();
  for (const note of state.notes) {
    let index = -1;
    state.lines.forEach((line, i) => {
      if (line.t <= note.t) index = i;
    });
    after.set(index, [...(after.get(index) ?? []), note]);
  }
  const rows: Row[] = (after.get(-1) ?? []).map((note) => ({ kind: "note", note }));
  state.lines.forEach((line, i) => {
    rows.push({ kind: "line", line });
    for (const note of after.get(i) ?? []) rows.push({ kind: "note", note });
  });
  return rows;
}

// m:ss since the session started, or h:mm:ss past an hour.
export function clock(seconds: number | null | undefined): string {
  const whole = Math.max(0, Math.floor(seconds ?? 0));
  const h = Math.floor(whole / 3600);
  const m = Math.floor((whole % 3600) / 60);
  const s = String(whole % 60).padStart(2, "0");
  return h ? `${h}:${String(m).padStart(2, "0")}:${s}` : `${m}:${s}`;
}

export function speaker(lane: Lane): "them" | "you" {
  return lane === "far" ? "them" : "you";
}

export function medianLatency(state: Pick<State, "latencies">): number | null {
  if (state.latencies.length === 0) return null;
  const ordered = [...state.latencies].sort((a, b) => a - b);
  return ordered[Math.floor(ordered.length / 2)];
}

export function isLive(state: Pick<State, "session">): boolean {
  return state.session === "live";
}

// Level bars span this range, in dBFS. Below -60 is silence for any purpose
// here; speech near -12 sits at four fifths of the bar.
export const METER_FLOOR_DB = -60;
export const METER_TARGET_DB = -12;

export function meterPercent(db: number | null | undefined): number {
  if (db == null || Number.isNaN(db)) return 0;
  const clamped = Math.min(0, Math.max(METER_FLOOR_DB, db));
  return Math.round(((clamped - METER_FLOOR_DB) / -METER_FLOOR_DB) * 100);
}

// How a level reads at a glance: "clip" near full scale, "quiet" under -50 (a
// monitor of an idle sink, or a microphone nobody speaks into), else "ok".
export function meterZone(db: number | null | undefined): "quiet" | "ok" | "clip" {
  if (db == null || db <= -50) return "quiet";
  if (db >= -3) return "clip";
  return "ok";
}

// Sources that suit a lane: inputs for the microphone, monitors for the far
// side. Sorted so the recommendation comes first, then defaults.
export function sourcesFor(state: Pick<State, "devices">, lane: Lane): DeviceSource[] {
  if (!state.devices) return [];
  const kind = lane === "mic" ? "input" : "monitor";
  const recommended = state.devices.recommended?.[lane]?.source;
  return state.devices.sources
    .filter((source) => source.kind === kind)
    .sort(
      (a, b) =>
        Number(b.name === recommended) - Number(a.name === recommended) ||
        Number(b.default) - Number(a.default),
    );
}

export interface LaneHealth {
  status: string;
  source: string | null;
  selected?: string | null;
  level: Level | null;
  problem: string | null;
}

// One lane as the person in the call needs to see it: is it captured, from
// where, how loud, and is anything wrong. `problem` is a short sentence or null.
export function laneHealth(state: Pick<State, "devices" | "levels">, lane: Lane): LaneHealth {
  const info = state.devices?.lanes?.[lane];
  if (!info) return { status: "unknown", source: null, level: null, problem: null };
  const level = info.source ? (state.levels[info.source] ?? null) : null;
  let problem: string | null = null;
  if (info.status === "retrying") problem = "source lost; reopening it";
  else if (info.status === "busy") problem = "held by susurro-capture";
  else if (level?.fault === "zeros") problem = "digital silence: wrong or dead device?";
  else if (level?.fault === "dc") problem = "DC offset: broken source, pick another";
  else if (info.status === "off" && info.selected === "auto") {
    problem = "nothing to follow: no call is playing";
  }
  return { status: info.status, source: info.source, selected: info.selected, level, problem };
}

export interface ProbeView {
  listening: boolean;
  heard: string | null;
  offer: boolean;
  silent: boolean;
  seconds?: number;
}

// The speech probe ("Find my microphone"), as the panel shows it. `offer`: the
// input that heard the user is not the one the mic lane captures yet.
export function probeView(state: Pick<State, "devices">): ProbeView {
  const probe = state.devices?.probe ?? null;
  const view: ProbeView = { listening: false, heard: null, offer: false, silent: false };
  if (probe?.state === "listening") return { ...view, listening: true, seconds: probe.seconds };
  if (probe?.state === "silent") return { ...view, silent: true };
  if (probe?.state === "heard") {
    const selected = state.devices?.lanes?.mic?.selected ?? null;
    return { ...view, heard: probe.source ?? null, offer: probe.source !== selected };
  }
  return view;
}

const REASONS: Readonly<Record<string, string>> = Object.freeze({
  call_app: "the call plays here",
  default_sink: "system output (no call playing yet)",
  default_source: "system default, measured",
  loudest_input: "the default is faulty or missing",
  speech: "it heard you speak",
  unmeasured: "not measured yet",
  none: "nothing suitable",
});

export function reasonText(reason: string): string {
  return REASONS[reason] ?? reason;
}

// What the link pill says while the socket is down.
export function linkText(state: Pick<State, "refused">, hasToken: boolean): string {
  if (!state.refused) return "reconnecting…";
  return hasToken
    ? "token refused: open the console link the core printed"
    : "no token in this link: open the console link the core printed";
}
