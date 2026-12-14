<script lang="ts">
  import { medianLatency } from "../../lib/state";
  import { supported } from "../../lib/wakelock";
  import { app } from "../../lib/store.svelte";

  const median = $derived(medianLatency(app.s));
  const context = $derived(app.s.context);
</script>

<dl class="grid grid-cols-[auto_1fr] gap-x-4 gap-y-2 text-small">
  <dt class="text-muted">Speech</dt><dd data-testid="status-stt">{app.s.stt}</dd>
  <dt class="text-muted">Hints</dt><dd data-testid="status-llm">{app.s.llm === "unknown" ? "not tested yet" : app.s.llm}</dd>
  <dt class="text-muted">Time to first token</dt>
  <dd>{median === null ? "not measured yet" : `${median} ms (median of the last ${app.s.latencies.length})`}</dd>
  <dt class="text-muted">Memory</dt>
  <dd>
    {#if context && context.notes > 0}{context.notes} {context.notes === 1 ? "summary" : "summaries"} of the earlier call{:else}nothing summarized yet{/if}
    {#if context?.compacting} · summarizing…{/if}
    {#if context?.omitted} · <span class="text-danger">a part is missing</span>{/if}
  </dd>
  <dt class="text-muted">Recording</dt><dd>{app.s.recordLevel}</dd>
</dl>
{#if !supported()}
  <p data-testid="wakelock-note" class="mt-4 rounded-control bg-surface-2 p-3 text-small text-muted">
    Your phone may lock the screen during the call. The console catches up when you reopen it. Keep the screen on in your
    phone's settings, or serve the console over HTTPS.
  </p>
{/if}
