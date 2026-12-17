import { describe, expect, it } from "vitest";
import {
  activity, audioPosition, bytesLabel, currentIndex, fold, hits, items, seekFor, sessionTime, span,
  DEFAULT_FILTERS, type Recording,
} from "./review";

const rec: Recording = {
  session_id: "s", profile_id: "p", language: "es", mode: "technical",
  started_at: "2026-11-30T13:10:00+00:00", ended_at: null,
  lines: [
    { lane: "far", text: "Hola, cuéntame de la migración.", t: 2, dur: 3, seq: 1 },
    { lane: "mic", text: "Claro.", t: 6, dur: 1, seq: 1 },
    { lane: "far", text: "¿Y el rollback?", t: 8, dur: 2, seq: 2 },
  ],
  hints: [{ hint_id: "h1", trigger: "manual", mode: "technical", text: "Mention two-pointer", reason: "complete", at: 7 }],
  questions: [{ ask_id: "q1", question: "Presupuesto?", answer: "Cuarenta mil", reason: "complete", at: 9 }],
  user_notes: [{ note_id: "n1", text: "pedir el fichero", t: 6 }],
  audio: { lanes: ["mic", "far"], rate: 16000, t0: 4, t1: 20, bytes: 1024 },
};

describe("items", () => {
  it("merges lines and notes by time, line before note at a tie", () => {
    const rows = items(rec, DEFAULT_FILTERS);
    expect(rows.map((r) => r.key)).toEqual(["line:far:1", "line:mic:1", "note:n1", "line:far:2"]);
  });
  it("adds hints and questions when asked, and drops a lane when filtered out", () => {
    const all = items(rec, { ...DEFAULT_FILTERS, hints: true, asks: true });
    expect(all.map((r) => r.kind)).toEqual(["line", "line", "note", "hint", "line", "ask"]);
    const themOnly = items(rec, { ...DEFAULT_FILTERS, you: false });
    expect(themOnly.some((r) => r.lane === "mic")).toBe(false);
  });
});

describe("currentIndex", () => {
  const rows = items(rec, DEFAULT_FILTERS);
  it("is -1 before the first line, then the last line started", () => {
    expect(currentIndex(rows, 1)).toBe(-1);
    expect(currentIndex(rows, 2)).toBe(0);
    expect(currentIndex(rows, 6.5)).toBe(1);
    expect(currentIndex(rows, 100)).toBe(3);
  });
});

describe("search", () => {
  const rows = items(rec, { ...DEFAULT_FILTERS, asks: true });
  it("ignores case and accents", () => {
    expect(fold("Migración")).toBe("migracion");
    expect(hits(rows, "MIGRACION")).toEqual([0]);
  });
  it("looks into notes and answers, and an empty query finds nothing", () => {
    expect(hits(rows, "fichero")).toEqual([2]);
    expect(hits(rows, "cuarenta")).toEqual([4]);
    expect(hits(rows, "  ")).toEqual([]);
  });
});

describe("timeline data", () => {
  it("spans to the end of whatever came last", () => {
    expect(span(rec)).toBe(20);
    expect(span({ ...rec, audio: null })).toBe(10);
  });
  it("merges touching segments per lane", () => {
    const touching = { ...rec, lines: [
      { lane: "far" as const, text: "a", t: 0, dur: 2, seq: 1 },
      { lane: "far" as const, text: "b", t: 2, dur: 1, seq: 2 },
      { lane: "far" as const, text: "c", t: 9, dur: 1, seq: 3 },
    ] };
    expect(activity(touching, "far")).toEqual([{ start: 0, end: 3 }, { start: 9, end: 10 }]);
    expect(activity(touching, "mic")).toEqual([]);
  });
});

describe("audio mapping", () => {
  it("offsets by where the audio starts, and is null outside it", () => {
    expect(audioPosition(rec.audio, 10)).toBe(6);
    expect(audioPosition(rec.audio, 3)).toBeNull();
    expect(audioPosition(null, 3)).toBeNull();
    expect(sessionTime(rec.audio!, 6)).toBe(10);
  });
  it("seeks a second before a line, clamped to the audio", () => {
    expect(seekFor(rec.audio, 10)).toBe(5);
    expect(seekFor(rec.audio, 4.5)).toBe(0);
    expect(seekFor(null, 0.5)).toBe(0);
  });
});

describe("bytesLabel", () => {
  it("scales", () => {
    expect(bytesLabel(0)).toBe("0 B");
    expect(bytesLabel(2048)).toBe("2 kB");
    expect(bytesLabel(230 * 1024 ** 2)).toBe("230 MB");
    expect(bytesLabel(3 * 1024 ** 3)).toBe("3.0 GB");
  });
});
