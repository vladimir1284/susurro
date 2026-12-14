<script lang="ts">
  // A past session on one timeline: audio, transcript, notes. Times are on the
  // session clock; the audio file's own clock starts at `audio.t0` (Player).
  import { tick, untrack } from "svelte";
  import Button from "../../components/ui/Button.svelte";
  import Chip from "../../components/ui/Chip.svelte";
  import Tabs from "../../components/ui/Tabs.svelte";
  import { notesFilename, notesMarkdown } from "../../lib/notes-export";
  import {
    bytesLabel, currentIndex, DEFAULT_FILTERS, hits, items, span, startedLabel, type Filters,
  } from "../../lib/review";
  import { clock } from "../../lib/state";
  import { app } from "../../lib/store.svelte";
  import { view } from "../../lib/view.svelte";
  import Player from "./Player.svelte";
  import ReviewTimeline from "./ReviewTimeline.svelte";

  let { id }: { id: string } = $props();

  const rec = $derived(app.s.review?.session_id === id ? app.s.review : null);
  const entry = $derived(app.s.sessions.find((s) => s.session_id === id));
  const total = $derived(rec ? Math.max(span(rec), 1) : 1);

  // The core answers `session.load` with an event or an error; with neither yet
  // the screen says it is loading, and with an error it says it could not open.
  const errorsAtOpen = untrack(() => app.errorSeq);
  const failed = $derived(!rec && app.errorSeq > errorsAtOpen);
  $effect(() => { app.loadSession(id); });

  let filters = $state<Filters>({ ...DEFAULT_FILTERS });
  let time = $state(0);
  let playing = $state(false);
  let query = $state("");
  let tab = $state("transcript");
  let follow = $state(true);
  let hitAt = $state(-1);
  let player = $state<Player>();
  let armed = $state<"audio" | "session" | null>(null);

  const rows = $derived(rec ? items(rec, filters) : []);
  const found = $derived(hits(rows, query));
  const marks = $derived(found.map((i) => rows[i].t));
  const current = $derived(rec ? currentIndex(rows, time) : -1);

  // Follow the audio unless the reader scrolled away.
  $effect(() => {
    if (!follow || current < 0) return;
    void tick().then(() => document.getElementById(`row-${current}`)?.scrollIntoView({ block: "center" }));
  });

  // The query changed: start again from the first hit.
  $effect(() => { void query; hitAt = -1; });

  function jump(t: number) {
    if (player) player.seekLine(t);
    else time = Math.max(0, t - 1);
  }
  function seek(t: number) {
    if (player) player.seek(t);
    else time = t;
  }
  function step(direction: 1 | -1) {
    if (found.length === 0) return;
    hitAt = (hitAt + direction + found.length) % found.length;
    const index = found[hitAt];
    follow = false;
    jump(rows[index].t);
    void tick().then(() => document.getElementById(`row-${index}`)?.scrollIntoView({ block: "center" }));
  }

  function download(text: string, name: string) {
    const url = URL.createObjectURL(new Blob([text], { type: "text/markdown" }));
    const a = document.createElement("a");
    a.href = url;
    a.download = name;
    a.click();
    URL.revokeObjectURL(url);
  }

  // The Markdown the core rendered arrives as an event; hand it over once.
  $effect(() => {
    const done = app.s.export;
    if (done && done.sessionId === id) {
      download(done.markdown, `susurro-${id}.md`);
      app.consumeExport();
    }
  });

  function exportNotes() {
    if (!rec) return;
    const notes = rec.user_notes.map((n) => ({ id: n.note_id, text: n.text, t: n.t }));
    const date = new Date(rec.started_at);
    download(notesMarkdown(notes, date), notesFilename(date));
  }

  function remove(what: "audio" | "session") {
    if (armed !== what) { armed = what; return; }
    armed = null;
    if (what === "audio") app.deleteAudio(id);
    else { app.deleteSession(id); view.go("/history"); }
  }

  function keydown(event: KeyboardEvent) {
    const target = event.target as HTMLElement | null;
    if (target?.closest("input, textarea, select, button, [role=slider], [contenteditable]")) return;
    if (!player || event.repeat) return;
    const moves: Record<string, number> = { ArrowLeft: -5, ArrowRight: 5, KeyJ: -15, KeyL: 15 };
    if (event.code === "Space") player.toggle();
    else if (event.code in moves) player.nudge(moves[event.code]);
    else return;
    event.preventDefault();
  }

  const tone = { far: "text-them", mic: "text-you" } as const;
  const label = { far: "THEM", mic: "YOU" } as const;
</script>

<svelte:window onkeydown={keydown} />

<div class="space-y-3">
  <div class="flex flex-wrap items-center gap-2">
    <Button variant="ghost" testid="back" onclick={() => view.go("/history")}>← Sessions</Button>
    {#if rec}
      <p data-testid="review-title" class="text-small text-muted">
        {rec.profile_id} · {startedLabel(rec.started_at)} · {clock(total)}{#if rec.audio}{" "}· <span class="font-medium text-danger">audio {bytesLabel(rec.audio.bytes)}</span>{/if}
      </p>
    {/if}
  </div>

  {#if !rec}
    <p data-testid="review-loading" class="py-6 text-center text-muted">
      {failed ? "This session could not be opened." : "Loading…"}
    </p>
  {:else}
    <div class="sticky top-0 z-10 space-y-2 bg-canvas pb-2">
      {#if rec.audio}
        <Player bind:this={player} src={app.audioUrl(id)} audio={rec.audio} {total} bind:time bind:playing />
      {:else}
        <p data-testid="no-audio-note" class="text-small text-muted">No audio was recorded for this session.</p>
      {/if}
      <ReviewTimeline {rec} {total} {time} {marks} onseek={seek} />
    </div>

    <div class="lg:hidden"><Tabs
      label="Review" idPrefix="review" bind:value={tab}
      tabs={[{ id: "transcript", label: "Transcript" }, { id: "notes", label: "Notes", badge: rec.user_notes.length }]}
    /></div>

    <div class="grid grid-cols-1 gap-4 lg:grid-cols-[minmax(0,1fr)_20rem]">
      <section id="review-panel" aria-label="Transcript" class={tab === "transcript" ? "" : "max-lg:hidden"}>
        <div class="mb-2 flex flex-wrap items-center gap-2">
          <input
            type="search" data-testid="search" placeholder="Search…" aria-label="Search the session" bind:value={query}
            onkeydown={(e) => { if (e.key === "Enter") { e.preventDefault(); step(e.shiftKey ? -1 : 1); } }}
            class="min-h-target min-w-0 flex-1 rounded-control border border-line-strong bg-raised px-3 text-body"
          />
          {#if query.trim()}<span data-testid="hit-count" class="text-small text-muted">{found.length === 0 ? "No matches" : `${hitAt + 1} / ${found.length}`}</span>{/if}
        </div>
        <div class="mb-2 flex flex-wrap gap-2" role="group" aria-label="Show">
          <Chip testid="f-them" pressed={filters.them} onclick={() => (filters.them = !filters.them)}>them</Chip>
          <Chip testid="f-you" pressed={filters.you} onclick={() => (filters.you = !filters.you)}>you</Chip>
          <Chip testid="f-notes" pressed={filters.notes} onclick={() => (filters.notes = !filters.notes)}>notes</Chip>
          <Chip testid="f-hints" pressed={filters.hints} onclick={() => (filters.hints = !filters.hints)}>hints</Chip>
          <Chip testid="f-asks" pressed={filters.asks} onclick={() => (filters.asks = !filters.asks)}>Q&amp;A</Chip>
        </div>
        <div class="relative">
          <div
            data-testid="review-transcript" role="region" aria-label="Transcript lines" lang={rec.language}
            onwheel={() => (follow = false)} ontouchmove={() => (follow = false)}
            class="max-h-[60dvh] overflow-y-auto rounded-card border border-line bg-surface px-3 py-2 text-body lg:max-h-[65dvh]"
          >
            {#each rows as row, i (row.key)}
              <button
                type="button" id="row-{i}" data-testid="review-row" data-kind={row.kind} onclick={() => { follow = true; jump(row.t); }}
                aria-current={i === current ? "true" : undefined}
                class="block w-full rounded-control px-1 py-1 text-left
                       {i === current ? 'bg-accent-soft' : ''} {found.includes(i) ? 'ring-1 ring-hint' : ''}
                       {row.kind === 'note' ? 'bg-note-soft text-note' : ''} {row.kind === 'hint' ? 'text-hint' : ''} {row.kind === 'ask' ? 'text-ask' : ''}"
              >
                <span class="mr-2 text-meta tabular-nums text-muted">{clock(row.t)}</span>
                {#if row.kind === "line" && row.lane}
                  <span class="mr-2 text-meta font-semibold {tone[row.lane]}">{label[row.lane]}</span>{row.text}
                {:else if row.kind === "note"}
                  <span class="mr-2 text-meta font-semibold">NOTE</span>{row.text}
                {:else if row.kind === "hint"}
                  <span class="mr-2 text-meta font-semibold">HINT</span>{row.text}
                {:else}
                  <span class="mr-2 text-meta font-semibold">Q</span>{row.text}
                  {#if row.answer}<span class="block pl-6 text-muted">{row.answer}</span>{/if}
                {/if}
              </button>
            {:else}
              <p class="py-4 text-center text-muted" data-testid="review-nothing">Nothing to show with these filters.</p>
            {/each}
          </div>
          {#if !follow && rec.audio}
            <div class="absolute inset-x-0 bottom-2 flex justify-center">
              <Button variant="primary" size="sm" testid="follow-audio" onclick={() => (follow = true)}>↓ Follow audio</Button>
            </div>
          {/if}
        </div>
      </section>

      <section aria-label="Notes" class="space-y-2 {tab === 'notes' ? '' : 'max-lg:hidden'}">
        <h3 class="text-small font-semibold">Notes</h3>
        <ul data-testid="review-notes">
          {#each rec.user_notes as note (note.note_id)}
            <li>
              <button
                type="button" data-testid="review-note" onclick={() => { follow = true; jump(note.t); }}
                class="flex min-h-target w-full items-baseline gap-2 rounded-control px-2 py-1.5 text-left text-note hover:bg-note-soft"
              >
                <span class="text-meta font-semibold tabular-nums">{clock(note.t)}</span>
                <span class="flex-1">{note.text}</span>
                <span class="text-meta text-muted" aria-hidden="true">jump ↗</span>
              </button>
            </li>
          {:else}
            <li class="px-2 py-2 text-small text-muted">No notes in this session.</li>
          {/each}
        </ul>
        <div class="flex flex-wrap gap-2 border-t border-line pt-2">
          <Button testid="export-md" onclick={() => app.exportSession(id)}>Export .md</Button>
          {#if rec.user_notes.length > 0}<Button testid="export-notes" variant="ghost" onclick={exportNotes}>Export notes</Button>{/if}
        </div>
        <div class="space-y-2 border-t border-line pt-2">
          {#if rec.audio}
            <Button testid="delete-audio" variant={armed === "audio" ? "danger-solid" : "danger"} onclick={() => remove("audio")}>
              {armed === "audio" ? "Delete audio?" : "Delete audio"}
            </Button>
            {#if armed === "audio"}<p class="text-meta text-danger" data-testid="delete-audio-warning">Frees {bytesLabel(rec.audio.bytes)}. The transcript stays.</p>{/if}
          {/if}
          <Button testid="delete-session" variant={armed === "session" ? "danger-solid" : "danger"} onclick={() => remove("session")}>
            {armed === "session" ? "Delete session?" : "Delete session"}
          </Button>
          {#if armed === "session"}<p class="text-meta text-danger" data-testid="delete-session-warning">Removes the transcript{rec.audio ? " and the audio" : ""}. It can't be undone.</p>{/if}
        </div>
      </section>
    </div>
  {/if}
</div>
