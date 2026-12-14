<script lang="ts">
  // The ⋯ menu of the phone layout. Problems are never only in here: the bar
  // shows them (see StatusBar).
  import Button from "../../components/ui/Button.svelte";
  import { applyTheme, savedTheme, type ThemeChoice } from "../../lib/theme";
  import { app } from "../../lib/store.svelte";
  import SegmentedControl from "../../components/ui/SegmentedControl.svelte";

  let { onstop }: { onstop: () => void } = $props();
  let theme = $state<ThemeChoice>(savedTheme());
  const lowerLabel = $derived(app.s.recordLevel === "audio" ? "Stop recording audio" : "Stop recording");
</script>

<div class="flex flex-col gap-2">
  <Button testid="menu-audio" onclick={() => app.openSheet("audio")}>Audio &amp; speakers</Button>
  <Button testid="menu-status" onclick={() => app.openSheet("status")}>Status</Button>
  <Button testid="menu-hints-auto" aria-pressed={app.s.hintsAuto === true} onclick={() => app.toggleAutoHints()}>
    Auto hints: {app.s.hintsAuto === false ? "off" : "on"}
  </Button>
  {#if app.s.recordLevel !== "off"}
    <Button testid="menu-recording-lower" onclick={() => app.lowerRecording()}>{lowerLabel}</Button>
  {/if}
  <div class="flex items-center justify-between py-1">
    <span class="text-small">Theme</span>
    <SegmentedControl
      label="Theme" testid="theme" value={theme}
      options={[{ id: "system", label: "System" }, { id: "light", label: "Light" }, { id: "dark", label: "Dark" }]}
      onchange={(id) => { theme = id as ThemeChoice; applyTheme(theme); }}
    />
  </div>
  <Button variant="danger-solid" testid="menu-stop" onclick={onstop}>Stop session</Button>
</div>
