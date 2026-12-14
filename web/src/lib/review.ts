// The review screen's logic, apart from the screen: what a loaded session
// shows, in what order, and which row is current at a given time.
//
// Every time here is on the session clock, which is also the audio's (the core
// writes each frame at its timestamp), except that a file that starts late
// (`audio.t0 > 0`) has its first sample at `t0`.

import { clock } from "./state";

export interface RecLine { lane: "far" | "mic"; text: string; t: number; dur: number; seq: number }
export interface RecHint { hint_id: string; trigger: string; mode: string; text: string; reason: string; at: number }
export interface RecQuestion { ask_id: string; question: string; answer: string; reason: string; at: number }
export interface RecNote { note_id: string; text: string; t: number }
export interface RecAudio { lanes: string[]; rate: number; t0: number; t1: number; bytes: number }

export interface Recording {
  session_id: string;
  profile_id: string;
  language: string;
  mode: string;
  started_at: string;
  ended_at: string | null;
  lines: RecLine[];
  hints: RecHint[];
  questions: RecQuestion[];
  user_notes: RecNote[];
  audio: RecAudio | null;
}

export type Kind = "line" | "note" | "hint" | "ask";

export interface Item {
  kind: Kind;
  t: number;
  // Stable key and the text searched.
  key: string;
  text: string;
  lane?: "far" | "mic";
  answer?: string;
}

export interface Filters { them: boolean; you: boolean; notes: boolean; hints: boolean; asks: boolean }

export const DEFAULT_FILTERS: Filters = { them: true, you: true, notes: true, hints: false, asks: false };

const ORDER: Record<Kind, number> = { line: 0, note: 1, ask: 2, hint: 3 };

// Lines, notes, and optionally hints and questions in one list, by time. Equal
// times keep line, note, question, hint order, so a note typed at the moment a
// line started follows it.
export function items(rec: Recording, filters: Filters): Item[] {
  const out: Item[] = [];
  for (const l of rec.lines) {
    if (l.lane === "far" ? !filters.them : !filters.you) continue;
    out.push({ kind: "line", t: l.t, key: `line:${l.lane}:${l.seq}`, text: l.text, lane: l.lane });
  }
  if (filters.notes) {
    for (const n of rec.user_notes) out.push({ kind: "note", t: n.t, key: `note:${n.note_id}`, text: n.text });
  }
  if (filters.hints) {
    for (const h of rec.hints) out.push({ kind: "hint", t: h.at, key: `hint:${h.hint_id}`, text: h.text });
  }
  if (filters.asks) {
    for (const q of rec.questions) {
      out.push({ kind: "ask", t: q.at, key: `ask:${q.ask_id}`, text: q.question, answer: q.answer });
    }
  }
  return out
    .map((item, index) => ({ item, index }))
    .sort((a, b) => a.item.t - b.item.t || ORDER[a.item.kind] - ORDER[b.item.kind] || a.index - b.index)
    .map(({ item }) => item);
}

// The last spoken line that started at or before `time`; -1 before the first.
export function currentIndex(rows: readonly Item[], time: number): number {
  let found = -1;
  for (let i = 0; i < rows.length; i++) {
    if (rows[i].kind === "line" && rows[i].t <= time) found = i;
    else if (rows[i].t > time) break;
  }
  return found;
}

// Lower case, accents removed: "Migración" matches "migracion".
export function fold(text: string): string {
  return text.normalize("NFD").replace(/\p{M}+/gu, "").toLowerCase();
}

// Indices of the rows whose text, or answer, contains the query.
export function hits(rows: readonly Item[], query: string): number[] {
  const needle = fold(query.trim());
  if (needle === "") return [];
  const found: number[] = [];
  rows.forEach((row, i) => {
    if (fold(row.text).includes(needle) || (row.answer && fold(row.answer).includes(needle))) found.push(i);
  });
  return found;
}

// How long the session ran: the end of whatever came last.
export function span(rec: Recording): number {
  let end = rec.audio?.t1 ?? 0;
  for (const l of rec.lines) end = Math.max(end, l.t + l.dur);
  for (const n of rec.user_notes) end = Math.max(end, n.t);
  for (const h of rec.hints) end = Math.max(end, h.at);
  for (const q of rec.questions) end = Math.max(end, q.at);
  return end;
}

export interface Segment { start: number; end: number }

// Where a lane spoke, merged when segments touch, for the timeline's strips.
export function activity(rec: Recording, lane: "far" | "mic"): Segment[] {
  const sorted = rec.lines
    .filter((l) => l.lane === lane)
    .map((l) => ({ start: l.t, end: l.t + Math.max(l.dur, 0.2) }))
    .sort((a, b) => a.start - b.start);
  const merged: Segment[] = [];
  for (const s of sorted) {
    const last = merged.at(-1);
    if (last && s.start <= last.end) last.end = Math.max(last.end, s.end);
    else merged.push({ ...s });
  }
  return merged;
}

// Where in the audio file a session time falls; null outside the recorded part.
export function audioPosition(audio: RecAudio | null, t: number): number | null {
  if (!audio || t < audio.t0 || t > audio.t1) return null;
  return t - audio.t0;
}

// The session time of a position in the audio file.
export function sessionTime(audio: RecAudio, position: number): number {
  return audio.t0 + position;
}

// Where playback starts for a line: a second earlier, because a line's start
// is approximate, and never before the audio.
export function seekFor(audio: RecAudio | null, t: number): number {
  const wanted = t - 1;
  if (!audio) return Math.max(0, wanted);
  return Math.max(0, Math.min(wanted, audio.t1) - audio.t0);
}

export function valueText(time: number, total: number): string {
  return `${clock(time)} of ${clock(total)}`;
}

export const SPEEDS: readonly number[] = [1, 1.25, 1.5, 2];

// "230 MB" from bytes; "0 B" for nothing.
export function bytesLabel(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 ** 2) return `${Math.round(bytes / 1024)} kB`;
  if (bytes < 1024 ** 3) return `${Math.round(bytes / 1024 ** 2)} MB`;
  return `${(bytes / 1024 ** 3).toFixed(1)} GB`;
}

// "2026-11-30 13:10" in the browser's time zone.
export function startedLabel(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}
