// Download the notes as a .md file and remember that they were exported.
import { notesFilename, notesMarkdown } from "../../lib/notes-export";
import type { Note } from "../../lib/state";
import { app } from "../../lib/store.svelte";

export default function exportNotes(notes: readonly Note[]): void {
  const now = new Date();
  const url = URL.createObjectURL(new Blob([notesMarkdown(notes, now)], { type: "text/markdown" }));
  const a = document.createElement("a");
  a.href = url;
  a.download = notesFilename(now);
  a.click();
  URL.revokeObjectURL(url);
  app.notesExported = true;
}
