<script lang="ts">
  import type { Snippet } from "svelte";
  type Tone = "neutral" | "ok" | "warn" | "danger" | "live";
  let { tone = "neutral", dot = false, testid, children }: {
    tone?: Tone; dot?: boolean; testid?: string; children: Snippet;
  } = $props();
  const cls: Record<Tone, string> = {
    neutral: "bg-surface-2 text-muted border-line",
    ok: "bg-them-soft text-them border-them",
    warn: "bg-hint-soft text-hint border-hint",
    danger: "bg-danger-soft text-danger border-danger",
    live: "bg-accent-soft text-accent border-accent",
  };
</script>

<span data-testid={testid} class="inline-flex items-center gap-1.5 rounded-pill border px-2.5 py-0.5 text-meta {cls[tone]}">
  {#if dot}<span aria-hidden="true">●</span>{/if}
  {@render children()}
</span>
