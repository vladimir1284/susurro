<script lang="ts">
  import type { Snippet } from "svelte";
  type Tone = "info" | "warn" | "danger";
  let { tone = "info", testid, children }: { tone?: Tone; testid?: string; children: Snippet } = $props();
  const cls: Record<Tone, string> = {
    info: "bg-surface-2 text-fg border-line",
    warn: "bg-hint-soft text-hint border-hint",
    danger: "bg-danger-soft text-danger border-danger",
  };
</script>

<div data-testid={testid} role={tone === "info" ? "status" : "alert"} class="border-b px-4 py-2 text-small {cls[tone]}">
  {@render children()}
</div>
