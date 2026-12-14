<script lang="ts">
  import { tick } from "svelte";
  import Tabs from "../../components/ui/Tabs.svelte";
  import { media, prefersReducedMotion } from "../../lib/media.svelte";
  import { app } from "../../lib/store.svelte";
  import AskPanel from "./AskPanel.svelte";
  import Composer from "./Composer.svelte";
  import HintCard from "./HintCard.svelte";
  import NotesPanel from "./NotesPanel.svelte";
  import StatusBar from "./StatusBar.svelte";
  import TranscriptView from "./TranscriptView.svelte";

  let { onstop }: { onstop: () => void } = $props();

  // Phone: three tabs. Wide: the transcript is always there; the side holds notes and questions.
  const phoneTabs = $derived([
    { id: "transcript", label: "Transcript" },
    { id: "notes", label: "Notes", badge: app.s.notes.length },
    { id: "ask", label: "Ask" },
  ]);
  const sideTabs = $derived(phoneTabs.slice(1));
  const side = $derived(app.tab === "ask" ? "ask" : "notes");

  // A wide screen has no "transcript" tab: show a sensible one on either side of the breakpoint.
  $effect(() => {
    if (media.wide && app.tab === "transcript") app.tab = "notes";
  });

  // R3: from a note to its row in the transcript, highlighted, and off the live edge.
  async function jumpToNote(id: string) {
    if (!media.wide && app.tab !== "transcript") app.tab = "transcript";
    await tick();
    const row = document.getElementById(`note-${id}`);
    if (!row) return;
    app.pinned = false;
    row.scrollIntoView({ block: "center", behavior: prefersReducedMotion() ? "auto" : "smooth" });
    app.highlightNoteId = id;
    setTimeout(() => { if (app.highlightNoteId === id) app.highlightNoteId = null; }, 1400);
  }

  // Wide screens: clicking a note in the transcript finds it in the notes panel.
  async function findInPanel(id: string) {
    if (!media.wide) return;
    app.tab = "notes";
    await tick();
    const item = document.getElementById(`notepanel-${id}`);
    item?.scrollIntoView({ block: "nearest" });
    app.highlightNoteId = id;
    setTimeout(() => { if (app.highlightNoteId === id) app.highlightNoteId = null; }, 1400);
  }
</script>

<div class="flex h-dvh flex-col bg-canvas text-fg">
  <StatusBar {onstop} />
  {#if media.wide}
    <div class="grid min-h-0 flex-1 grid-cols-[minmax(0,1fr)_20rem] lg:grid-cols-[minmax(0,1fr)_26rem]">
      <section class="flex min-h-0 flex-col border-r border-line">
        <h2 class="px-3 pt-2 text-small font-semibold text-muted">Transcript</h2>
        <TranscriptView onnote={findInPanel} />
        <div class="border-t border-line p-2"><Composer kind="note" /></div>
      </section>
      <aside class="flex min-h-0 flex-col gap-2 p-2">
        <HintCard />
        <Tabs tabs={sideTabs} label="Notes and questions" idPrefix="side" bind:value={app.tab} />
        <div id="side-panel" role="tabpanel" aria-labelledby="side-{side}" class="flex min-h-0 flex-1 flex-col rounded-card border border-line bg-surface">
          {#if side === "notes"}<NotesPanel onjump={jumpToNote} />{:else}<AskPanel />{/if}
        </div>
        {#if side === "ask"}<Composer kind="ask" />{/if}
      </aside>
    </div>
  {:else}
    <div class="p-2"><HintCard /></div>
    <Tabs tabs={phoneTabs} bind:value={app.tab} label="Call views" idPrefix="phone" />
    <div id="phone-panel" role="tabpanel" aria-labelledby="phone-{app.tab}" class="flex min-h-0 flex-1 flex-col">
      {#if app.tab === "transcript"}<TranscriptView onnote={() => {}} />
      {:else if app.tab === "notes"}<NotesPanel onjump={jumpToNote} />
      {:else}<AskPanel />{/if}
    </div>
    <div class="border-t border-line bg-surface p-2 pb-[calc(0.5rem+env(safe-area-inset-bottom))]">
      <Composer kind={app.tab === "ask" ? "ask" : "note"} />
    </div>
  {/if}
</div>
