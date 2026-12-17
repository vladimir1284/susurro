<script lang="ts">
  import Meter from "../../components/ui/Meter.svelte";
  import type { Lane } from "../../lib/protocol";
  import { laneHealth, meterZone } from "../../lib/state";
  import { app } from "../../lib/store.svelte";

  let { lane, showMeter = true }: { lane: Lane; showMeter?: boolean } = $props();
  // Level bars come from their own store: this redraws at 10 Hz, the page does not.
  const health = $derived(laneHealth({ devices: app.s.devices, levels: app.levels }, lane));
  const up = $derived(app.s.lanes[lane] === "up");
  const bad = $derived(health.problem !== null);
</script>

<span
  data-testid="lane-{lane}" data-problem={bad} title={health.problem ?? health.source ?? ""}
  class="inline-flex items-center gap-1.5 rounded-pill border px-2.5 py-0.5 text-meta
         {bad ? 'border-danger bg-danger-soft text-danger' : up ? 'border-them bg-them-soft text-them' : 'border-line bg-surface-2 text-muted'}"
>
  <span aria-hidden="true">{up ? "●" : "○"}</span>{lane}
  {#if bad}<span class="sr-only">: {health.problem}</span>{/if}
  {#if showMeter && health.source}
    <span class="w-8"><Meter label="{lane} level" db={health.level?.peak ?? -60} zone={meterZone(health.level?.peak)} fault={Boolean(health.level?.fault)} /></span>
  {/if}
</span>
