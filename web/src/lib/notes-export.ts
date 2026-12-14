// The notes as a Markdown file, in the format the core's own export uses
// (`- [m:ss] text`), so that `bench/merge_notes.py --notes-file` places each
// note at its time. Built on the client from the state, so it works with
// recording off.

import { clock, type Note } from "./state";

function pad(n: number): string {
  return String(n).padStart(2, "0");
}

export function stamp(date: Date): string {
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ` +
    `${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

export function notesMarkdown(notes: readonly Note[], date: Date): string {
  const lines = notes.map((note) => `- [${clock(note.t)}] ${note.text.replace(/\s*\n\s*/g, " ")}`);
  return `# Susurro notes (${stamp(date)})\n\n${lines.join("\n")}\n`;
}

// Letters, digits and dashes only.
export function notesFilename(date: Date): string {
  return `susurro-notes-${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}` +
    `-${pad(date.getHours())}${pad(date.getMinutes())}.md`;
}

// The span a list of notes covers, "m:ss–m:ss", or one time for a single note.
export function notesSpan(notes: readonly Note[]): string {
  if (notes.length === 0) return "";
  const times = notes.map((n) => n.t);
  const first = clock(Math.min(...times));
  const last = clock(Math.max(...times));
  return first === last ? first : `${first}–${last}`;
}
