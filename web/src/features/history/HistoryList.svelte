<script lang="ts">
  import Button from "../../components/ui/Button.svelte";
  import { bytesLabel, startedLabel } from "../../lib/review";
  import { clock } from "../../lib/state";
  import { app } from "../../lib/store.svelte";
  import { view } from "../../lib/view.svelte";

  const rows = $derived(app.s.sessions);
  // Deleting takes two presses; the second names what is freed.
  let armed = $state<string | null>(null);

  function remove(id: string) {
    if (armed === id) {
      armed = null;
      app.deleteSession(id);
    } else armed = id;
  }
</script>

<div class="space-y-4">
  <h2 class="text-body font-semibold">Sessions</h2>

  {#if rows.length === 0}
    <div data-testid="history-empty" class="rounded-card border border-line bg-surface p-5 text-center">
      {#if app.s.recording || app.s.recordFromConsole}
        <p class="text-body">No recorded sessions yet.</p>
        <p class="mt-1 text-small text-muted">Choose what to record on Home before you press Start.</p>
      {:else}
        <p class="text-body">Recording is off.</p>
        <p class="mt-1 text-small text-muted">Nothing is saved while it is off. Turn it on in <code>core.toml</code> to keep sessions here.</p>
      {/if}
    </div>
  {/if}

  <ul class="space-y-3">
    {#each rows as row (row.session_id)}
      <li data-testid="session-row" data-id={row.session_id} class="rounded-card border border-line bg-surface p-3">
        <div class="flex flex-wrap items-baseline gap-x-2">
          <h3 class="text-body font-medium">{row.profile_id}</h3>
          <span class="text-small text-muted">{startedLabel(row.started_at)} · {clock(row.duration_s)}</span>
        </div>
        <p class="text-small text-muted">
          {row.lines} lines · {row.user_notes} notes
          {#if row.audio_bytes > 0}
            · <span data-testid="session-audio" class="font-medium text-danger">audio {bytesLabel(row.audio_bytes)}</span>
          {/if}
        </p>
        <div class="mt-2 flex flex-wrap gap-2">
          <Button variant="primary" testid="session-open" onclick={() => view.go("/history", [row.session_id])}>Open</Button>
          <Button testid="session-delete" variant={armed === row.session_id ? "danger-solid" : "danger"} onclick={() => remove(row.session_id)}>
            {armed === row.session_id ? "Delete?" : "Delete"}
          </Button>
        </div>
        {#if armed === row.session_id}
          <p class="mt-1 text-meta text-danger" data-testid="session-delete-warning">
            This removes the transcript{row.audio_bytes > 0 ? ` and frees ${bytesLabel(row.audio_bytes)} of audio` : ""}. It can't be undone.
          </p>
        {/if}
      </li>
    {/each}
  </ul>

  {#if app.s.disk}
    <p data-testid="disk" class="text-meta text-muted">
      Sessions use {bytesLabel(app.s.disk.usedBytes)}; {bytesLabel(app.s.disk.freeBytes)} free on that disk.
    </p>
  {/if}
</div>
