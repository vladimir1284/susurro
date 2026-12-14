import { describe, expect, it } from "vitest";
import { notesFilename, notesMarkdown, notesSpan } from "./notes-export";

const when = new Date(2026, 11, 13, 14, 48);
const notes = [
  { id: "n-1", text: "Two failed deploys: ask for the postmortem", t: 30 },
  { id: "n-2", text: "MQTT bridge story\nwent well", t: 66.4 },
  { id: "n-3", text: "after the hour", t: 3723 },
];

describe("notes export", () => {
  it("uses the format merge_notes reads: - [m:ss] text", () => {
    const text = notesMarkdown(notes, when);
    expect(text).toBe(
      "# Susurro notes (2026-12-13 14:48)\n\n" +
        "- [0:30] Two failed deploys: ask for the postmortem\n" +
        "- [1:06] MQTT bridge story went well\n" +
        "- [1:02:03] after the hour\n",
    );
  });

  it("every note line matches the pattern of bench/merge_notes.py", () => {
    // Copy of `_STAMP` in bench/merge_notes.py.
    const stamp = /^\s*(?:-\s*)?\[?(?:(\d+):)?(\d{1,2}):(\d{2})\]?\s+(.*)$/;
    const lines = notesMarkdown(notes, when).split("\n").filter((l) => l.startsWith("- ["));
    expect(lines).toHaveLength(3);
    for (const line of lines) expect(line).toMatch(stamp);
  });

  it("file name has letters, digits and dashes only", () => {
    expect(notesFilename(when)).toBe("susurro-notes-2026-12-13-1448.md");
    expect(notesFilename(when)).toMatch(/^[A-Za-z0-9.-]+$/);
  });

  it("the span", () => {
    expect(notesSpan([])).toBe("");
    expect(notesSpan([notes[0]])).toBe("0:30");
    expect(notesSpan(notes)).toBe("0:30–1:02:03");
  });
});
