<script lang="ts">
  import RemoteModelPill from "../../components/RemoteModelPill.svelte";
  import Button from "../../components/ui/Button.svelte";
  import Pill from "../../components/ui/Pill.svelte";
  import { media } from "../../lib/media.svelte";
  import { clock, laneHealth, medianLatency } from "../../lib/state";
  import { app } from "../../lib/store.svelte";
  import LaneIndicator from "./LaneIndicator.svelte";

  let { onstop }: { onstop: () => void } = $props();

  const LATENCY_BUDGET_MS = 1000;
  const median = $derived(medianLatency(app.s));
  const recording = $derived(app.s.recordLevel !== "off");
  const problems = $derived.by(() => {
    const out: string[] = [];
    for (const lane of ["mic", "far"] as const) {
      const p = laneHealth({ devices: app.s.devices, levels: app.levels }, lane).problem;
      if (p) out.push(`${lane}: ${p}`);
    }
    if (app.s.llm === "unavailable") out.push("no model server");
    if (app.s.context?.omitted) out.push("summaries fell behind");
    return out;
  });

  // Time since the session started: the last `t` seen plus the time since it arrived.
  let now = $state(Date.now());
  $effect(() => {
    const timer = setInterval(() => (now = Date.now()), 1000);
    return () => clearInterval(timer);
  });
  const elapsed = $derived(app.clockAt ? clock(app.clockAt.t + (now - app.clockAt.at) / 1000) : null);
</script>

<header class="flex min-h-14 flex-nowrap items-center gap-2 overflow-x-auto border-b border-line bg-surface px-3 py-2">
  <Pill testid="session-pill" tone="live">{app.s.session}{#if elapsed}{" "}{elapsed}{/if}</Pill>
  <LaneIndicator lane="mic" />
  <LaneIndicator lane="far" />
  <RemoteModelPill />
  {#if recording}
    <span data-testid="recording-pill"><Pill tone="danger" dot>rec{app.s.recordLevel === "audio" ? " audio" : ""}</Pill></span>
    {#if media.wide && app.s.recordLevel !== "off"}
      <Button size="sm" variant="ghost" testid="recording-lower" onclick={() => app.lowerRecording()}
        title="Record less from now on; the session goes on">
        {app.s.recordLevel === "audio" ? "stop audio" : "stop recording"}
      </Button>
    {/if}
  {/if}
  {#if media.wide && median !== null}
    <span data-testid="latency-pill" data-over={median > LATENCY_BUDGET_MS}><Pill tone={median > LATENCY_BUDGET_MS ? "warn" : "neutral"}>{median} ms</Pill></span>
  {/if}
  {#if app.s.stt === "loading"}<span data-testid="model-pill"><Pill tone="warn">loading speech model…</Pill></span>
  {:else if app.s.llm === "unavailable"}<span data-testid="model-pill"><Pill tone="danger">no model server</Pill></span>{/if}

  <span class="flex-1"></span>

  {#if media.wide}
    <span role="group" aria-label="Loudspeaker filter" class="flex items-center gap-1"
      title="Raise it when what the speakers play shows up as your words. Too high also drops your own quiet words.">
      <Button size="sm" variant="ghost" testid="bleed-down" aria-label="Lower the loudspeaker filter" disabled={!app.s.connected} onclick={() => app.bleed(-1)}>−</Button>
      <span data-testid="bleed-value"><Pill>speakers {app.s.bleedRatio === null ? "–" : app.s.bleedRatio === 0 ? "off" : `×${app.s.bleedRatio}`}</Pill></span>
      <Button size="sm" variant="ghost" testid="bleed-up" aria-label="Raise the loudspeaker filter" disabled={!app.s.connected} onclick={() => app.bleed(1)}>+</Button>
    </span>
    <Button size="sm" variant="secondary" testid="hints-auto" aria-pressed={app.s.hintsAuto === true}
      title="Whether a hint is written by itself each time the other party stops talking. The Hint button and questions work either way."
      disabled={!app.s.connected} onclick={() => app.toggleAutoHints()}>auto hints: {app.s.hintsAuto === false ? "off" : "on"}</Button>
    <Button size="sm" variant="secondary" testid="audio" onclick={() => app.openSheet("audio")}>Audio</Button>
    <Button size="sm" variant="secondary" testid="status-open" onclick={() => app.openSheet("status")}>Status</Button>
    <Button size="sm" variant="danger" testid="stop" disabled={!app.s.connected} onclick={onstop}>Stop</Button>
  {:else}
    <span class="relative">
      <Button size="md" variant="secondary" testid="menu" aria-label="More" onclick={() => app.openSheet("menu")}>⋯</Button>
      {#if problems.length}<span data-testid="menu-problem" class="absolute -right-0.5 -top-0.5 size-2.5 rounded-pill bg-danger" aria-hidden="true"></span>{/if}
    </span>
  {/if}
</header>

{#if problems.length}
  <div data-testid="problems" role="alert" class="border-b border-danger bg-danger-soft px-4 py-2 text-small text-danger">
    {problems.join(" · ")}
  </div>
{/if}
