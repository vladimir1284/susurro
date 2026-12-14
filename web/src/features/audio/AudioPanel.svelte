<script lang="ts">
  // Device choice per lane, level meters, "Find my microphone", every source.
  // Used as a screen (Prepare) and inside a sheet (live).
  import Button from "../../components/ui/Button.svelte";
  import Meter from "../../components/ui/Meter.svelte";
  import type { Lane } from "../../lib/protocol";
  import { laneHealth, meterZone, probeView, reasonText, sourcesFor } from "../../lib/state";
  import { app } from "../../lib/store.svelte";

  // `managed`: a sheet that opens and closes the device metering itself.
  let { managed = false }: { managed?: boolean } = $props();

  const lanes: { lane: Lane; title: string; hint: string }[] = [
    { lane: "mic", title: "Your microphone", hint: "mic" },
    { lane: "far", title: "The call", hint: "far: what your speakers or headset play" },
  ];

  const devices = $derived(app.s.devices);
  const probe = $derived(probeView(app.s));
  const labelOf = (name: string | null) =>
    name === null ? "" : (devices?.sources.find((s) => s.name === name)?.label ?? name);

  function options(lane: Lane) {
    const out: { value: string; label: string }[] = [{ value: "", label: "— not captured here —" }];
    if (lane === "far") out.push({ value: "auto", label: "Follow the call (auto)" });
    const recommended = devices?.recommended?.[lane]?.source;
    for (const source of sourcesFor(app.s, lane)) {
      const marks: string[] = [];
      if (source.name === recommended) marks.push("recommended");
      if (source.default) marks.push("default");
      if (source.apps.length) marks.push(`plays: ${source.apps.join(", ")}`);
      out.push({ value: source.name, label: source.label + (marks.length ? ` · ${marks.join(" · ")}` : "") });
    }
    return out;
  }

  function note(lane: Lane) {
    const health = laneHealth({ devices, levels: app.levels }, lane);
    const rec = devices?.recommended?.[lane];
    let text = health.problem;
    if (text && rec?.source && rec.source !== health.source) {
      text += ` Try ${labelOf(rec.source)} (${reasonText(rec.reason)}).`;
    }
    if (!text && !health.selected) {
      text = rec?.source ? `Not captured. Recommended: ${labelOf(rec.source)} (${reasonText(rec.reason)}).` : "Not captured.";
    } else if (!text && health.selected === "auto") {
      text = `Following the call: ${labelOf(health.source)}.`;
    }
    return { text: text ?? "", problem: health.problem !== null };
  }

  // The screen opens the panel for the core (devices.open) and closes it again.
  $effect(() => {
    if (managed) return;
    app.audioScreen = true;
    app.send({ type: "devices.open" });
    return () => {
      app.audioScreen = false;
      app.send({ type: "devices.close" });
    };
  });
</script>

{#if devices === null}
  <p data-testid="audio-empty" class="rounded-card border border-line bg-surface p-4 text-small text-muted">
    This core doesn't capture audio itself. Lanes come from <code>susurro-capture</code> on the machine hosting the call.
  </p>
{:else}
  <p class="mb-3 text-small text-muted">Speak, and play something from the call: each bar should move.</p>
  <div class="space-y-5">
    {#each lanes as { lane, title, hint } (lane)}
      {@const health = laneHealth({ devices, levels: app.levels }, lane)}
      {@const n = note(lane)}
      <div data-testid="audio-lane-{lane}">
        <label for="audio-{lane}" class="block text-small font-medium">{title} <span class="text-muted">({hint})</span></label>
        <select
          id="audio-{lane}" data-testid="audio-{lane}" disabled={!app.s.connected}
          value={devices.lanes[lane]?.selected ?? ""}
          onchange={(e) => app.selectSource(lane, e.currentTarget.value === "" ? null : e.currentTarget.value)}
          class="mt-1 min-h-target w-full rounded-control border border-line-strong bg-raised px-3 text-body"
        >
          {#each options(lane) as option (option.value)}<option value={option.value}>{option.label}</option>{/each}
        </select>
        <div class="mt-2 flex items-center gap-3">
          <div class="flex-1"><Meter label="{lane} level" db={health.level?.peak ?? -60} zone={meterZone(health.level?.peak)} fault={Boolean(health.level?.fault)} /></div>
          <span data-testid="audio-db-{lane}" class="w-20 text-right font-mono text-meta text-muted">{health.level ? `${health.level.peak.toFixed(0)} dBFS` : ""}</span>
        </div>
        <p data-testid="audio-note-{lane}" data-problem={n.problem} class="mt-1 text-small {n.problem ? 'text-danger' : 'text-muted'}">{n.text}</p>
        {#if lane === "mic"}
          <div class="mt-2 flex flex-wrap items-center gap-2">
            <Button testid="audio-probe" disabled={!app.s.connected || probe.listening} onclick={() => app.probeMic()}>Find my microphone</Button>
            <span data-testid="audio-probe-text" aria-live="polite" class="text-small {probe.silent ? 'text-danger' : 'text-muted'}">
              {#if probe.listening}Listening: speak normally for {probe.seconds} s…
              {:else if probe.heard}{probe.offer ? `Heard you on ${labelOf(probe.heard)}.` : `Heard you on ${labelOf(probe.heard)}, the microphone in use.`}
              {:else if probe.silent}No input rose while you spoke: is the microphone muted, or too far away?{/if}
            </span>
            {#if probe.offer && probe.heard}
              {@const heard = probe.heard}
              <Button variant="primary" testid="audio-probe-use" onclick={() => app.selectSource("mic", heard)}>Use it</Button>
            {/if}
          </div>
        {/if}
      </div>
    {/each}
    <details data-testid="audio-all" class="rounded-card border border-line p-3">
      <summary class="min-h-target cursor-pointer py-2 text-small font-medium">All sources</summary>
      <ul data-testid="audio-sources" class="space-y-3">
        {#each devices.sources as source (source.name)}
          {@const uses = (["mic", "far"] as const).filter((l) => devices.lanes[l]?.source === source.name)}
          <li data-name={source.name}>
            <div class="text-small">{source.label}</div>
            <Meter label="{source.label} level" db={app.levels[source.name]?.peak ?? -60} zone={meterZone(app.levels[source.name]?.peak)} fault={Boolean(app.levels[source.name]?.fault)} />
            <div class="text-meta text-muted">
              {[source.kind === "input" ? "input" : "monitor", source.default ? "default" : null,
                source.apps.length ? `plays: ${source.apps.join(", ")}` : null,
                uses.length ? `in use: ${uses.join(", ")}` : null].filter(Boolean).join(" · ")}
            </div>
          </li>
        {/each}
      </ul>
    </details>
  </div>
{/if}
