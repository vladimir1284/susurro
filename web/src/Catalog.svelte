<script lang="ts">
  import Button from "./components/ui/Button.svelte";
  import Pill from "./components/ui/Pill.svelte";
  import Meter from "./components/ui/Meter.svelte";
  import { applyTheme, savedTheme, type ThemeChoice } from "./lib/theme";

  let choice = $state<ThemeChoice>(savedTheme());
  function pick(c: ThemeChoice) { choice = c; applyTheme(c); }
</script>

<main class="mx-auto max-w-3xl space-y-8 p-3 sm:p-4">
  <header class="flex flex-wrap items-center justify-between gap-3">
    <h1 class="text-glance font-semibold">Susurro design catalog</h1>
    <div role="radiogroup" aria-label="Theme" class="flex gap-1">
      {#each ["system", "light", "dark"] as c}
        <Button variant={choice === c ? "primary" : "secondary"} size="sm" role="radio" aria-checked={choice === c} onclick={() => pick(c as ThemeChoice)}>{c}</Button>
      {/each}
    </div>
  </header>

  <section class="space-y-3">
    <h2 class="text-meta uppercase tracking-wider text-muted">Buttons</h2>
    <div class="flex flex-wrap gap-2">
      <Button variant="primary">Start</Button>
      <Button variant="hint" size="lg">Hint</Button>
      <Button>Secondary</Button>
      <Button variant="ghost">Ghost</Button>
      <Button variant="danger">Delete</Button>
      <Button variant="danger-solid">Stop</Button>
      <Button disabled>Disabled</Button>
      <Button loading>Saving</Button>
    </div>
  </section>

  <section class="space-y-3">
    <h2 class="text-meta uppercase tracking-wider text-muted">Pills</h2>
    <div class="flex flex-wrap gap-2">
      <Pill>idle</Pill><Pill tone="ok" dot>mic</Pill><Pill tone="warn">slow</Pill>
      <Pill tone="danger" dot>recording</Pill><Pill tone="live" dot>live</Pill>
    </div>
  </section>

  <section class="space-y-3">
    <h2 class="text-meta uppercase tracking-wider text-muted">Meter (quiet, ok, clip, fault)</h2>
    <div class="max-w-xs space-y-2">
      <Meter db={-50} zone="quiet" /><Meter db={-14} zone="ok" /><Meter db={-1} zone="clip" /><Meter db={-60} fault />
    </div>
  </section>

  <section class="rounded-card border border-hint bg-hint-soft p-4">
    <p class="text-glance leading-normal text-hint">Ask which regions they are considering first.</p>
  </section>
</main>
