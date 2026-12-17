<script lang="ts">
  import { tick } from "svelte";
  import Button from "../../components/ui/Button.svelte";
  import { clock, speaker, timeline } from "../../lib/state";
  import { app } from "../../lib/store.svelte";

  let { onnote }: { onnote: (id: string) => void } = $props();

  const rows = $derived(timeline(app.s));
  const open = $derived((["far", "mic"] as const).filter((lane) => app.s.partials[lane]));
  let box: HTMLDivElement;
  let seenAtUnpin = $state(0);
  const unseen = $derived(app.pinned ? 0 : Math.max(0, app.s.lines.length - seenAtUnpin));

  function onscroll() {
    const near = box.scrollHeight - box.scrollTop - box.clientHeight < 40;
    if (near !== app.pinned) {
      app.pinned = near;
      if (!near) seenAtUnpin = app.s.lines.length;
    }
  }

  // Follow the end while pinned.
  $effect(() => {
    void rows.length;
    void app.s.partials.far?.text;
    void app.s.partials.mic?.text;
    if (app.pinned) void tick().then(() => { box.scrollTop = box.scrollHeight; });
  });

  export function jumpToLive() {
    app.pinned = true;
    void tick().then(() => { box.scrollTop = box.scrollHeight; });
  }

  const tone = { far: "text-them", mic: "text-you" } as const;
</script>

<div class="relative min-h-0 flex-1">
  <div
    bind:this={box} {onscroll} data-testid="transcript" role="log" aria-live="polite" aria-label="Transcript"
    lang={app.profile?.language}
    class="h-full overflow-y-auto px-3 py-2 text-body sm:text-lead"
  >
    {#each rows as row (row.kind === "line" ? `${row.line.lane}:${row.line.seq}` : `note-${row.note.id}`)}
      {#if row.kind === "line"}
        <p class="py-1">
          <span class="mr-2 text-meta font-semibold uppercase {tone[row.line.lane]}">{speaker(row.line.lane) === "them" ? "THEM" : "YOU"}</span>{row.line.text}
        </p>
      {:else}
        <button
          type="button" id="note-{row.note.id}" data-testid="note-row" onclick={() => onnote(row.note.id)}
          class="my-1 block w-full rounded-control bg-note-soft px-2 py-1 text-left text-note
                 {app.highlightNoteId === row.note.id ? 'ring-2 ring-accent bg-accent-soft' : ''}"
        >
          <span class="mr-2 text-meta font-semibold">NOTE {clock(row.note.t)}</span>{row.note.text}
        </button>
      {/if}
    {/each}
    {#each open as lane (lane)}
      <p class="py-1 italic text-muted" data-testid="partial-{lane}">
        <span class="mr-2 text-meta font-semibold uppercase">{lane === "far" ? "THEM" : "YOU"}</span>{app.s.partials[lane]?.text}
      </p>
    {/each}
    {#if rows.length === 0 && open.length === 0}
      <p class="py-4 text-center text-muted">Nothing said yet.</p>
    {/if}
  </div>
  {#if !app.pinned}
    <div class="pointer-events-none absolute inset-x-0 bottom-2 flex justify-center">
      <span class="pointer-events-auto">
        <Button variant="primary" size="sm" testid="jump-to-live" onclick={jumpToLive}>
          ↓ Jump to live{#if unseen > 0} · {unseen} new{/if}
        </Button>
      </span>
    </div>
  {/if}
</div>
