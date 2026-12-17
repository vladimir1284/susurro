<script lang="ts">
  import Button from "../../components/ui/Button.svelte";
  import { notesFilename, notesMarkdown } from "../../lib/notes-export";
  import { clock } from "../../lib/state";
  import { app } from "../../lib/store.svelte";

  let { onjump }: { onjump: (id: string) => void } = $props();

  const canCopy = typeof navigator !== "undefined" && Boolean(navigator.clipboard);

  export function exportNotes() {
    const now = new Date();
    const blob = new Blob([notesMarkdown(app.s.notes, now)], { type: "text/markdown" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = notesFilename(now);
    a.click();
    URL.revokeObjectURL(url);
    app.notesExported = true;
  }

  async function copy() {
    await navigator.clipboard.writeText(notesMarkdown(app.s.notes, new Date()));
    app.notesExported = true;
  }
</script>

<div class="flex min-h-0 flex-1 flex-col">
  <p class="px-3 pt-2 text-meta text-muted">Private. Not sent to the model.</p>
  <ul data-testid="notes-list" class="min-h-0 flex-1 overflow-y-auto px-2 py-1">
    {#each app.s.notes as note (note.id)}
      <li>
        <button
          type="button" id="notepanel-{note.id}" data-testid="note-item" onclick={() => onjump(note.id)}
          class="flex min-h-target w-full items-baseline gap-2 rounded-control px-2 py-1.5 text-left text-note hover:bg-note-soft"
        >
          <span class="text-meta font-semibold">{clock(note.t)}</span>
          <span class="flex-1">{note.text}</span>
          <span class="text-meta text-muted" aria-hidden="true">jump ↗</span>
        </button>
      </li>
    {:else}
      <li class="px-2 py-4 text-small text-muted" data-testid="notes-empty">Notes you type during the call show up here, and stay after it ends.</li>
    {/each}
  </ul>
  {#if app.s.notes.length > 0}
    <div class="flex gap-2 border-t border-line p-2">
      <Button testid="notes-export" onclick={exportNotes}>Export notes (.md)</Button>
      {#if canCopy}<Button testid="notes-copy" variant="ghost" onclick={copy}>Copy</Button>{/if}
    </div>
  {/if}
</div>
