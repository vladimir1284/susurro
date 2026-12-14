// Port of the view-model classes of tests/test_console.py (TestViewModel,
// TestHistoryViewModel, TestLatencyViewModel, TestProbeText,
// TestQuestionViewModel, TestNotesViewModel), plus the new behaviour from the
// redesign spec: F12 (a replayed final is not shown twice) and D7 (notes
// outlive Stop and are cleared when the next session goes live).
//
// The old tests ran in a browser page; the reducer is pure, so they run here
// with no page and no core.

import { describe, expect, it } from "vitest";
import {
  apply, bleedStep, clock, initial, laneHealth, medianLatency, meterPercent, meterZone,
  pendingAsk, probeView, sourcesFor, timeline, linkText, reasonText,
  type State,
} from "./state";
import type { AppEvent } from "./protocol";

// Events are written as the core sends them, so they are loosely typed here.
type Raw = Record<string, unknown> & { type: string };
const run = (events: Raw[]): State =>
  events.reduce((state, event) => apply(state, event as unknown as AppEvent), initial());

const STATE = (session: string, extra: Raw = { type: "" }) => {
  const { type: _t, ...rest } = extra;
  return {
    type: "state", session, stt: "r", llm: "r",
    lanes: session === "live" ? { mic: "up", far: "up" } : { mic: "down", far: "down" },
    ...rest,
  };
};
const final = (text: string, t: number, seq: number, lane = "far"): Raw => ({
  type: "transcript.final", lane, text, t, dur: 1, seq,
});

describe("view model", () => {
  it("starts empty", () => {
    expect(run([]).session).toBe("idle");
  });

  it("a partial is replaced, not appended", () => {
    const state = run([
      { type: "transcript.partial", lane: "far", text: "so tell", t: 1 },
      { type: "transcript.partial", lane: "far", text: "so tell me", t: 1 },
    ]);
    expect(state.partials.far?.text).toBe("so tell me");
    expect(state.lines).toHaveLength(0);
  });

  it("a final commits and clears its own lane only", () => {
    const state = run([
      { type: "transcript.partial", lane: "far", text: "so tell", t: 1 },
      { type: "transcript.partial", lane: "mic", text: "well I", t: 1 },
      final("So tell me.", 1, 1),
    ]);
    expect(state.lines.map((l) => l.text)).toEqual(["So tell me."]);
    expect(state.partials.far).toBeNull();
    // The other lane may still have an utterance open.
    expect(state.partials.mic?.text).toBe("well I");
  });

  it("hint deltas accumulate", () => {
    const state = run([
      { type: "hint.start", hint_id: "h-1", trigger: "manual", mode: "x" },
      { type: "hint.delta", hint_id: "h-1", text: "one " },
      { type: "hint.delta", hint_id: "h-1", text: "two" },
    ]);
    expect(state.hint?.text).toBe("one two");
    expect(state.hint?.done).toBe(false);
  });

  it("a delta for a superseded hint is discarded", () => {
    // Two generations can overlap when a speculative hint is cancelled late.
    const state = run([
      { type: "hint.start", hint_id: "h-2", trigger: "manual", mode: "x" },
      { type: "hint.delta", hint_id: "h-1", text: "stale" },
      { type: "hint.delta", hint_id: "h-2", text: "fresh" },
    ]);
    expect(state.hint?.text).toBe("fresh");
  });

  it("a cancelled hint is removed, not greyed out", () => {
    const state = run([
      { type: "hint.start", hint_id: "h-1", trigger: "speculative", mode: "x" },
      { type: "hint.delta", hint_id: "h-1", text: "half an answer" },
      { type: "hint.end", hint_id: "h-1", reason: "cancelled" },
    ]);
    expect(state.hint).toBeNull();
  });

  it("a completed hint keeps its text and metrics", () => {
    const state = run([
      { type: "hint.start", hint_id: "h-1", trigger: "manual", mode: "x" },
      { type: "hint.delta", hint_id: "h-1", text: "done" },
      { type: "hint.end", hint_id: "h-1", reason: "complete", tokens: 4, ttft_ms: 780 },
    ]);
    expect(state.hint?.text).toBe("done");
    expect(state.hint?.done).toBe(true);
    expect(state.hint?.ttft_ms).toBe(780);
  });

  it("leaving live clears the transcript", () => {
    const state = run([STATE("live"), final("said", 1, 1), STATE("configured")]);
    expect(state.lines).toHaveLength(0);
  });

  it("the bleed ratio follows the core", () => {
    expect(run([STATE("idle", { type: "", bleed_ratio: 2.0 })]).bleedRatio).toBe(2.0);
  });

  it("a state without the ratio keeps the last one", () => {
    const state = run([STATE("idle", { type: "", bleed_ratio: 3 }), STATE("live")]);
    expect(state.bleedRatio).toBe(3);
  });

  it("bleed steps land on the next step, not past it or in place", () => {
    expect([
      bleedStep(0, 1), bleedStep(2, 1), bleedStep(2.5, 1), bleedStep(2.5, -1),
      bleedStep(1, -1), bleedStep(0, -1), bleedStep(8, 1), bleedStep(null, 1),
    ]).toEqual([1, 3, 3, 2, 0, 0, 8, 1]);
  });

  it("errors are kept but bounded", () => {
    const state = run(
      Array.from({ length: 8 }, (_, i) => ({ type: "error", code: `e${i}`, detail: "d" })),
    );
    expect(state.errors).toHaveLength(5);
    expect(state.errors[4].code).toBe("e7");
  });

  it("unknown events are ignored", () => {
    // A newer core may send events this console does not know yet.
    expect(run([{ type: "something.new", payload: 1 }]).session).toBe("idle");
  });
});

const DEVICES: Raw = {
  type: "devices",
  sources: [
    { name: "out.monitor", label: "Speakers", kind: "monitor", default: true, apps: [] },
    { name: "bt.monitor", label: "Headset", kind: "monitor", default: false, apps: ["chrome"] },
    { name: "csctek", label: "CSCTEK", kind: "input", default: true, apps: [] },
    { name: "fifine", label: "fifine", kind: "input", default: false, apps: [] },
  ],
  lanes: {
    mic: { selected: "csctek", source: "csctek", status: "ok" },
    far: { selected: "auto", source: "bt.monitor", status: "retrying" },
  },
  recommended: {
    mic: { source: "fifine", reason: "loudest_input" },
    far: { source: "bt.monitor", reason: "call_app" },
  },
};

describe("audio sources and meters", () => {
  it("meter scale", () => {
    expect([-90, -60, -30, -12, 0, 3, null].map(meterPercent)).toEqual([0, 0, 50, 80, 100, 100, 0]);
    expect([null, -55, -20, -1].map(meterZone)).toEqual(["quiet", "quiet", "ok", "clip"]);
  });

  it("each lane is offered its kind, recommended first", () => {
    const state = run([DEVICES]);
    expect((["mic", "far"] as const).map((l) => sourcesFor(state, l).map((s) => s.name))).toEqual([
      ["fifine", "csctek"],
      ["bt.monitor", "out.monitor"],
    ]);
  });

  it("a microphone of zeros is a problem", () => {
    // The CSCTEK input of 2026-11-23: 45 minutes of exact zeros, unnoticed.
    const health = laneHealth(
      run([DEVICES, { type: "levels", levels: { csctek: { peak: -90, rms: -90, fault: "zeros" } } }]),
      "mic",
    );
    expect(health.problem).toMatch(/^digital silence/);
    expect(health.level?.fault).toBe("zeros");
  });

  it("a lost source is a problem", () => {
    const health = laneHealth(run([DEVICES]), "far");
    expect(health.status).toBe("retrying");
    expect(health.problem).toContain("reopening");
  });

  it("levels replace rather than merge", () => {
    const level = { peak: -10, rms: -20, fault: null };
    const state = run([
      { type: "levels", levels: { a: level } },
      { type: "levels", levels: { b: level } },
    ]);
    expect(Object.keys(state.levels)).toEqual(["b"]);
  });

  it("each probe state reads", () => {
    const at = (probe: unknown, selected: string | null = null) =>
      probeView(
        run([{
          type: "devices", sources: [], recommended: {},
          lanes: {
            mic: { selected, source: selected, status: "ok" },
            far: { selected: null, source: null, status: "off" },
          },
          probe,
        }]),
      );
    expect(at(null)).toEqual({ listening: false, heard: null, offer: false, silent: false });
    expect(at({ state: "listening", seconds: 3 })).toMatchObject({ listening: true, seconds: 3 });
    expect(at({ state: "heard", source: "fifine" })).toMatchObject({ heard: "fifine", offer: true });
    expect(at({ state: "heard", source: "fifine" }, "fifine")).toMatchObject({
      heard: "fifine", offer: false,
    });
    expect(at({ state: "silent" }).silent).toBe(true);
  });

  it("reasons and link text read", () => {
    expect(reasonText("call_app")).toBe("the call plays here");
    expect(reasonText("unheard_of")).toBe("unheard_of");
    expect(linkText({ refused: false }, true)).toBe("reconnecting…");
    expect(linkText({ refused: true }, false)).toMatch(/^no token/);
    expect(linkText({ refused: true }, true)).toMatch(/^token refused/);
  });
});

describe("history", () => {
  it("recording defaults to off", () => {
    expect(run([]).recording).toBe(false);
  });

  it("the flag follows the core", () => {
    expect(run([{ type: "sessions", recording: true, sessions: [] }]).recording).toBe(true);
  });

  it("a listing replaces the previous one", () => {
    // A delete answers with a fresh listing; merging would leave the deleted
    // session on screen.
    const state = run([
      { type: "sessions", recording: true, sessions: [{ session_id: "a" }] },
      { type: "sessions", recording: true, sessions: [] },
    ]);
    expect(state.sessions).toHaveLength(0);
  });

  it("an export is held until replaced", () => {
    const state = run([{ type: "export", session_id: "a", markdown: "# Session a" }]);
    expect(state.export).toEqual({ sessionId: "a", markdown: "# Session a" });
  });
});

describe("latency", () => {
  const hint = (id: string, reason: string, ttft?: number): Raw[] => [
    { type: "hint.start", hint_id: id, trigger: "manual", mode: "x" },
    { type: "hint.end", hint_id: id, reason, ...(ttft === undefined ? {} : { ttft_ms: ttft }) },
  ];

  it("is empty until something is measured", () => {
    expect(run([]).latencies).toHaveLength(0);
  });

  it("keeps a measurement from each hint", () => {
    expect(run(hint("h-1", "complete", 400)).latencies).toEqual([400]);
  });

  it("a cancelled hint still counts", () => {
    // It measured the model either way.
    expect(run(hint("h-1", "cancelled", 250)).latencies).toEqual([250]);
  });

  it("the window is bounded", () => {
    const events = Array.from({ length: 15 }, (_, i) => hint(`h-${i}`, "complete", i)).flat();
    expect(run(events).latencies).toHaveLength(9);
  });

  it("the median is reported, not the last value", () => {
    // One slow hint should not make a good session look broken.
    const events = [300, 320, 310, 4000].flatMap((v, i) => hint(`h-${i}`, "complete", v));
    expect(medianLatency(run(events))).toBe(320);
  });

  it("no measurements means no median", () => {
    expect(medianLatency(run([]))).toBeNull();
  });
});

describe("question thread", () => {
  const START: Raw = { type: "ask.start", ask_id: "q-1", question: "How much?" };

  it("an answer accumulates under its question", () => {
    const { asks } = run([
      START,
      { type: "ask.delta", ask_id: "q-1", text: "40k " },
      { type: "ask.delta", ask_id: "q-1", text: "for phase one." },
      { type: "ask.end", ask_id: "q-1", reason: "complete", ttft_ms: 800 },
    ]);
    expect(asks).toEqual([{
      id: "q-1", question: "How much?", text: "40k for phase one.", done: true,
      reason: "complete", failed: false, cancelled: false, ttft_ms: 800,
    }]);
  });

  it("a cancelled answer stays with what it wrote", () => {
    // Not like a hint, which vanishes: this one was asked for on purpose.
    const { asks } = run([
      START,
      { type: "ask.delta", ask_id: "q-1", text: "40k" },
      { type: "ask.end", ask_id: "q-1", reason: "cancelled" },
    ]);
    expect(asks[0].text).toBe("40k");
    expect(asks[0].cancelled).toBe(true);
  });

  it("a replayed thread is not doubled", () => {
    // A reconnecting console is sent every question again.
    const { asks } = run([
      START,
      { type: "ask.delta", ask_id: "q-1", text: "40k" },
      START,
      { type: "ask.delta", ask_id: "q-1", text: "40k" },
    ]);
    expect(asks).toHaveLength(1);
    expect(asks[0].text).toBe("40k");
  });

  it("a delta for an unknown question is ignored", () => {
    expect(run([{ type: "ask.delta", ask_id: "q-9", text: "x" }]).asks).toEqual([]);
  });

  it("the pending question is the unfinished last one", () => {
    expect(pendingAsk(run([START]))?.id).toBe("q-1");
    expect(
      pendingAsk(run([START, { type: "ask.end", ask_id: "q-1", reason: "complete" }])),
    ).toBeNull();
  });

  it("leaving live clears the thread", () => {
    const state = run([
      START,
      { type: "context", notes: 2, literal_lines: 9, compacting: false, omitted: false },
      STATE("configured"),
    ]);
    expect([state.asks, state.context]).toEqual([[], null]);
  });

  it("the context report is kept", () => {
    expect(
      run([{ type: "context", notes: 2, literal_lines: 9, compacting: true, omitted: false }])
        .context,
    ).toEqual({ notes: 2, literalLines: 9, compacting: true, omitted: false });
  });
});

describe("notes and the timeline", () => {
  const rows = (events: Raw[]) =>
    timeline(run(events)).map((r) => (r.kind === "note" ? r.note.text : r.line.text));
  const NOTE: Raw = { type: "note", note_id: "n-1", text: "N", t: 5 };

  it("a note sits after the last line before it", () => {
    expect(
      rows([
        final("one", 1, 1),
        final("three", 30, 2),
        // Lanes finalize out of time order; the line stays where it arrived.
        final("two", 10, 1, "mic"),
        { type: "note", note_id: "n-1", text: "N", t: 20 },
      ]),
    ).toEqual(["one", "three", "two", "N"]);
  });

  it("a note before any line comes first", () => {
    const kinds = timeline(
      run([{ type: "note", note_id: "n-1", text: "N", t: 0.5 }, final("one", 1, 1)]),
    ).map((r) => r.kind);
    expect(kinds).toEqual(["note", "line"]);
  });

  it("a replayed note is not shown twice", () => {
    expect(run([NOTE, NOTE]).notes).toHaveLength(1);
  });

  it("the kept notes replace what was held, and an empty list clears them", () => {
    const kept = { type: "notes", notes: [{ note_id: "n-1", text: "kept", t: 3 }] };
    expect(run([NOTE, kept]).notes).toEqual([{ id: "n-1", text: "kept", t: 3 }]);
    expect(run([NOTE, { type: "notes", notes: [] }]).notes).toEqual([]);
  });

  it("clock", () => {
    expect([clock(75), clock(3700), clock(0)]).toEqual(["1:15", "1:01:40", "0:00"]);
  });

  // D7: notes outlive Stop, so they can still be exported afterwards.
  it("notes survive leaving the session", () => {
    expect(run([STATE("live"), NOTE, STATE("configured")]).notes).toHaveLength(1);
    expect(run([STATE("live"), NOTE, STATE("idle")]).notes).toHaveLength(1);
  });

  it("notes are cleared when the next session goes live", () => {
    const state = run([STATE("live"), NOTE, STATE("configured"), STATE("live")]);
    expect(state.notes).toHaveLength(0);
  });

  it("a state update while live keeps the notes", () => {
    expect(run([STATE("live"), NOTE, STATE("live")]).notes).toHaveLength(1);
  });

  it("the rest of the session is still cleared on leaving", () => {
    const state = run([
      STATE("live"), final("said", 1, 1), NOTE,
      { type: "hint.start", hint_id: "h", trigger: "manual", mode: "x" },
      STATE("configured"),
    ]);
    expect([state.lines, state.hint, state.asks, state.context]).toEqual([[], null, [], null]);
  });
});

describe("a replayed transcript (F12)", () => {
  it("a final sent again is not shown twice", () => {
    const state = run([final("hello", 1, 1), final("hello", 1, 1)]);
    expect(state.lines).toHaveLength(1);
  });

  it("the same seq on the other lane is a different line", () => {
    // `seq` counts per lane, so lane + seq is the key.
    const state = run([final("far", 1, 1, "far"), final("mic", 1, 1, "mic")]);
    expect(state.lines.map((l) => l.text)).toEqual(["far", "mic"]);
  });

  it("a replayed thread keeps its order and still closes the open partial", () => {
    const state = run([
      final("one", 1, 1),
      final("two", 2, 2),
      { type: "transcript.partial", lane: "far", text: "thr", t: 3 },
      final("one", 1, 1),
    ]);
    expect(state.lines.map((l) => l.text)).toEqual(["one", "two"]);
    expect(state.partials.far).toBeNull();
  });
});

describe("connection", () => {
  it("refused only counts while disconnected", () => {
    expect(run([{ type: "connection", connected: false, refused: true }]).refused).toBe(true);
    expect(run([{ type: "connection", connected: true, refused: true }]).refused).toBe(false);
  });

  const UP: Raw = { type: "connection", connected: true };
  const DOWN: Raw = { type: "connection", connected: false };

  it("a session stopped and started while down does not merge into the old one", () => {
    // seq restarts with each session: without the reset, B's first lines would
    // be taken for A's and hidden.
    const state = run([
      UP, STATE("live"), final("A one", 1, 1), final("A two", 2, 2),
      DOWN, UP, STATE("live"), final("B one", 1, 1),
    ]);
    expect(state.lines.map((l) => l.text)).toEqual(["B one"]);
  });

  it("a reconnect into the same session ends with what the core replays", () => {
    const state = run([
      UP, STATE("live"), final("one", 1, 1), DOWN,
      UP, STATE("live"), final("one", 1, 1), final("two", 2, 2),
    ]);
    expect(state.lines.map((l) => l.text)).toEqual(["one", "two"]);
  });

  it("notes the core no longer holds are dropped on reconnect", () => {
    // A restarted core holds no notes and sends no `notes` event.
    const state = run([
      UP, STATE("live"), { type: "note", note_id: "n-1", text: "x", t: 1 }, STATE("idle"),
      DOWN, UP, STATE("idle"),
    ]);
    expect(state.notes).toEqual([]);
  });

  it("an unfinished hint and open partials do not stay frozen while down", () => {
    const state = run([
      UP, STATE("live"),
      { type: "transcript.partial", lane: "far", text: "so", t: 1 },
      { type: "hint.start", hint_id: "h", trigger: "manual", mode: "x" },
      DOWN,
    ]);
    expect(state.hint).toBeNull();
    expect(state.partials.far).toBeNull();
  });

  it("a finished hint stays on screen while down", () => {
    const state = run([
      UP, STATE("live"),
      { type: "hint.start", hint_id: "h", trigger: "manual", mode: "x" },
      { type: "hint.end", hint_id: "h", reason: "done", tokens: 3, ttft_ms: 100 },
      DOWN,
    ]);
    expect(state.hint?.done).toBe(true);
  });
});
