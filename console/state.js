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
  session: "idle",
  // What the core will load, so the console can offer a choice instead of
  // requiring the id to be known in advance.
  profiles: [],
  lanes: { mic: "down", far: "down" },
  // The loudspeaker rule for the mic lane: mic sound quieter than this many
  // times the far lane is taken for the speakers and silenced. 0 is off. Null
  // until the core reports it.
  bleedRatio: null,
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
  recording: false,
  sessions: [],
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
      return { ...state, connected: event.connected };

    case "state":
      return {
        ...state,
        session: event.session,
        lanes: { ...event.lanes },
        bleedRatio: event.bleed_ratio ?? state.bleedRatio,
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
              context: null,
            }
          : {}),
      };

    case "profiles":
      return { ...state, profiles: event.profiles };

    case "sessions":
      return { ...state, recording: event.recording, sessions: event.sessions };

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
