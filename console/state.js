// Pure view model for the console.
//
// Every protocol event goes through `apply`, which returns a new state. No DOM,
// no WebSocket, no timers — so the behaviour that is easy to get wrong (a
// partial that must be replaced rather than appended, a cancelled hint that
// must vanish rather than linger) is testable without a browser.

export const EMPTY = Object.freeze({
  // Whether the socket is up. Without this the console looks exactly the same
  // disconnected as connected: the last state it saw stays on screen, the
  // controls stay enabled, and a press does nothing with no explanation.
  connected: false,
  // Set when the core closed the socket over the token (1008): retrying will
  // not help, and "reconnecting" would send the user looking at the core.
  refused: false,
  session: "idle",
  // What the core will load, so the console can offer a choice instead of
  // requiring the id to be known in advance.
  profiles: [],
  lanes: { mic: "down", far: "down" },
  // The loudspeaker rule for the mic lane: mic sound quieter than this many
  // times the far lane is taken for the speakers and silenced. 0 is off. Null
  // until the core reports it.
  bleedRatio: null,
  // Whether a hint starts by itself when the other party stops talking. Null
  // until the core reports it.
  hintsAuto: null,
  // What the two models are actually doing, as the core reports it.
  stt: "ready",
  llm: "unknown",
  // Committed transcript, oldest first. Never revised.
  lines: [],
  // One open partial per lane, or null. Replaced on every recognizer pass.
  partials: { mic: null, far: null },
  hint: null,
  // Questions typed into the console and their answers, oldest first. Unlike
  // hints, a cancelled or failed answer stays: it was asked for on purpose.
  asks: [],
  // Notes the user typed during the call, oldest first: { id, text, t } with
  // t on the transcript's clock, so they sort among the lines.
  notes: [],
  // What a question would be given right now, as the core reports it: how many
  // notes summarize the oldest part of the call, whether a summary is being
  // written, and whether lines are being left out because summarizing fell
  // behind. Null until the first report.
  context: null,
  // The profile open in the editor, or null when it is closed. Held
  // separately from `profiles` because that list carries labels only.
  editing: null,
  saved: null,
  // Recorded sessions, and whether the core is writing them right now. The
  // flag is rendered prominently: a tool that records conversations without
  // saying so is not one anybody should trust.
  // The last few measured times to first token. The median of a handful is
  // what tells you whether a call is inside the latency budget; a single
  // number swings too much to read mid-conversation.
  latencies: [],
  // `recording`: whether the configuration records sessions by default.
  // `recordLevel`: what the live session is writing right now (off,
  // transcript, audio), from `state`; this is what the indicator shows.
  // `recordDefault` and `recordFromConsole`: the level a session gets unless
  // chosen, and whether the console may choose.
  recording: false,
  recordLevel: "off",
  recordDefault: "off",
  recordFromConsole: false,
  sessions: [],
  // Audio sources the core captures itself, and what each lane uses, as the
  // last `devices` event said. Null when the core does not capture devices
  // (lanes then come from susurro-capture).
  devices: null,
  // Latest level per source: { peak, rms, fault } in dBFS. Replaced, not
  // merged, ten times a second: a source that stopped being metered must not
  // keep its last bar.
  levels: {},
  export: null,
  errors: [],
});

// The values the console steps through. Coarse on purpose: it is changed mid-call
// by someone watching the far voice appear in their own lane, and each press has
// to make a difference they can see. 8 is the most the core accepts.
export const BLEED_STEPS = Object.freeze([0, 1, 1.5, 2, 3, 4, 6, 8]);

// The next step up (direction 1) or down (-1) from the current ratio, which may
// sit between steps when it came from the core's configuration.
export function bleedStep(current, direction) {
  const value = current ?? 0;
  if (direction > 0) {
    return BLEED_STEPS.find((step) => step > value) ?? BLEED_STEPS.at(-1);
  }
  return [...BLEED_STEPS].reverse().find((step) => step < value) ?? 0;
}

export function initial() {
  return structuredClone(EMPTY);
}

export function apply(state, event) {
  switch (event.type) {
    case "connection":
      return {
        ...state,
        connected: event.connected,
        refused: !event.connected && Boolean(event.refused),
      };

    case "state":
      return {
        ...state,
        session: event.session,
        lanes: { ...event.lanes },
        bleedRatio: event.bleed_ratio ?? state.bleedRatio,
        hintsAuto: event.hints_auto ?? state.hintsAuto,
        recordLevel: event.recording ?? state.recordLevel,
        stt: event.stt,
        llm: event.llm,
        // Leaving a live session clears what was said. The transcript belongs
        // to the session, and showing the last one behind the next is worse
        // than showing nothing.
        ...(event.session === "idle" || event.session === "configured"
          ? {
              lines: [],
              partials: { mic: null, far: null },
              hint: null,
              asks: [],
              notes: [],
              context: null,
            }
          : {}),
      };

    case "profiles":
      return { ...state, profiles: event.profiles };

    case "sessions":
      return {
        ...state,
        recording: event.recording,
        recordDefault: event.record?.default ?? state.recordDefault,
        recordFromConsole: event.record?.from_console ?? state.recordFromConsole,
        sessions: event.sessions,
      };

    case "export":
      return {
        ...state,
        export: { sessionId: event.session_id, markdown: event.markdown },
      };

    case "profile":
      return { ...state, editing: event.profile, saved: null };

    case "transcript.partial":
      return {
        ...state,
        partials: { ...state.partials, [event.lane]: { text: event.text, t: event.t } },
      };

    case "transcript.final":
      return {
        ...state,
        lines: [
          ...state.lines,
          { lane: event.lane, text: event.text, t: event.t, seq: event.seq },
        ],
        // The final supersedes the partial on its own lane only. The other
        // lane may still have an utterance open.
        partials: { ...state.partials, [event.lane]: null },
      };

    case "hint.start":
      return {
        ...state,
        hint: {
          id: event.hint_id,
          trigger: event.trigger,
          mode: event.mode,
          text: "",
          done: false,
        },
      };

    case "hint.delta":
      // A delta for a superseded hint is discarded rather than appended. Two
      // generations can overlap when a speculative hint is cancelled late.
      if (!state.hint || state.hint.id !== event.hint_id) return state;
      return { ...state, hint: { ...state.hint, text: state.hint.text + event.text } };

    case "hint.end":
      if (!state.hint || state.hint.id !== event.hint_id) return state;
      // A cancelled hint is removed, not greyed out. It was generated for a
      // question the other party has already moved on from, so leaving it on
      // screen competes with whatever comes next. Its latency still counts:
      // the model was measured either way.
      if (event.reason === "cancelled") {
        return {
          ...state,
          latencies:
            event.ttft_ms != null
              ? [...state.latencies, event.ttft_ms].slice(-9)
              : state.latencies,
          hint: null,
        };
      }
      return {
        ...state,
        latencies:
          event.ttft_ms != null
            ? [...state.latencies, event.ttft_ms].slice(-9)
            : state.latencies,
        hint: {
          ...state.hint,
          done: true,
          failed: event.reason === "error",
          tokens: event.tokens,
          ttft_ms: event.ttft_ms,
        },
      };

    case "ask.start": {
      // A console that reconnects is sent the whole thread again; a question
      // it already has is replaced, not shown twice.
      const fresh = { id: event.ask_id, question: event.question, text: "", done: false };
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
      return state;
  }
}

//: Questions kept on screen. A long call can have many; the oldest scroll away
//: here, but stay in the recording.
const MAX_ASKS = 30;

function updateAsk(state, id, change) {
  if (!state.asks.some((ask) => ask.id === id)) return state;
  return { ...state, asks: state.asks.map((ask) => (ask.id === id ? change(ask) : ask)) };
}

export function pendingAsk(state) {
  const last = state.asks.at(-1);
  return last && !last.done ? last : null;
}

// Transcript lines and notes in one list. Lines keep the order they arrived in
// (finals of the two lanes do not arrive in time order, and reordering them
// under the reader would be worse); each note goes after the last line that
// started no later than it was typed.
export function timeline(state) {
  const after = new Map();
  for (const note of state.notes) {
    let index = -1;
    state.lines.forEach((line, i) => {
      if (line.t <= note.t) index = i;
    });
    after.set(index, [...(after.get(index) ?? []), note]);
  }
  const rows = (after.get(-1) ?? []).map((note) => ({ kind: "note", note }));
  state.lines.forEach((line, i) => {
    rows.push({ kind: "line", line });
    for (const note of after.get(i) ?? []) rows.push({ kind: "note", note });
  });
  return rows;
}

// m:ss since the session started, or h:mm:ss past an hour.
export function clock(seconds) {
  const whole = Math.max(0, Math.floor(seconds ?? 0));
  const h = Math.floor(whole / 3600);
  const m = Math.floor((whole % 3600) / 60);
  const s = String(whole % 60).padStart(2, "0");
  return h ? `${h}:${String(m).padStart(2, "0")}:${s}` : `${m}:${s}`;
}

export function speaker(lane) {
  return lane === "far" ? "them" : "you";
}

export function medianLatency(state) {
  if (state.latencies.length === 0) return null;
  const ordered = [...state.latencies].sort((a, b) => a - b);
  return ordered[Math.floor(ordered.length / 2)];
}

export function isLive(state) {
  return state.session === "live";
}

// Level bars span this range, in dBFS. Below -60 is silence for any purpose
// here; speech near -12 sits at four fifths of the bar.
export const METER_FLOOR_DB = -60;
export const METER_TARGET_DB = -12;

export function meterPercent(db) {
  if (db == null || Number.isNaN(db)) return 0;
  const clamped = Math.min(0, Math.max(METER_FLOOR_DB, db));
  return Math.round(((clamped - METER_FLOOR_DB) / -METER_FLOOR_DB) * 100);
}

// How a level reads at a glance: "clip" near full scale, "quiet" under -50
// (a monitor of an idle sink, or a microphone nobody speaks into), else "ok".
export function meterZone(db) {
  if (db == null || db <= -50) return "quiet";
  if (db >= -3) return "clip";
  return "ok";
}

// Sources that suit a lane: inputs for the microphone, monitors for the far
// side. Sorted so the recommendation comes first, then defaults.
export function sourcesFor(state, lane) {
  if (!state.devices) return [];
  const kind = lane === "mic" ? "input" : "monitor";
  const recommended = state.devices.recommended?.[lane]?.source;
  return state.devices.sources
    .filter((source) => source.kind === kind)
    .sort((a, b) =>
      (b.name === recommended) - (a.name === recommended) || (b.default - a.default));
}

// One lane as the person in the call needs to see it: is it captured, from
// where, how loud, and is anything wrong. `problem` is a short sentence or null.
export function laneHealth(state, lane) {
  const info = state.devices?.lanes?.[lane];
  if (!info) return { status: "unknown", source: null, level: null, problem: null };
  const level = info.source ? state.levels[info.source] ?? null : null;
  let problem = null;
  if (info.status === "retrying") problem = "source lost; reopening it";
  else if (info.status === "busy") problem = "held by susurro-capture";
  else if (level?.fault === "zeros") problem = "digital silence: wrong or dead device?";
  else if (level?.fault === "dc") problem = "DC offset: broken source, pick another";
  else if (info.status === "off" && info.selected === "auto") {
    problem = "nothing to follow: no call is playing";
  }
  return { status: info.status, source: info.source, selected: info.selected, level, problem };
}

// The speech probe ("Find my microphone"), as the panel shows it. `offer`:
// the input that heard the user is not the one the mic lane captures yet.
export function probeView(state) {
  const probe = state.devices?.probe ?? null;
  const view = { listening: false, heard: null, offer: false, silent: false };
  if (probe?.state === "listening") return { ...view, listening: true, seconds: probe.seconds };
  if (probe?.state === "silent") return { ...view, silent: true };
  if (probe?.state === "heard") {
    const selected = state.devices.lanes?.mic?.selected ?? null;
    return { ...view, heard: probe.source, offer: probe.source !== selected };
  }
  return view;
}

const REASONS = Object.freeze({
  call_app: "the call plays here",
  default_sink: "system output (no call playing yet)",
  default_source: "system default, measured",
  loudest_input: "the default is faulty or missing",
  speech: "it heard you speak",
  unmeasured: "not measured yet",
  none: "nothing suitable",
});

export function reasonText(reason) {
  return REASONS[reason] ?? reason;
}

// What the link pill says while the socket is down.
export function linkText(state, hasToken) {
  if (!state.refused) return "reconnecting…";
  return hasToken
    ? "token refused: open the console link the core printed"
    : "no token in this link: open the console link the core printed";
}
