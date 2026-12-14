<script lang="ts">
  import Button from "../../components/ui/Button.svelte";
  import Chip from "../../components/ui/Chip.svelte";
  import Kbd from "../../components/ui/Kbd.svelte";
  import { media } from "../../lib/media.svelte";
  import { app, HINT_STYLES } from "../../lib/store.svelte";

  const short = { conversational: "talk", technical: "tech", business: "biz" } as const;
  const hint = $derived(app.s.hint);
  const meta = $derived.by(() => {
    if (!hint) return "";
    const parts: string[] = [hint.trigger, hint.mode];
    if (hint.failed) parts.push("failed");
    else if (!hint.done) parts.push("writing…");
    if (hint.ttft_ms != null) parts.push(`${hint.ttft_ms} ms to first token`);
    return parts.join(" · ");
  });
</script>

<section aria-label="Hint" class="rounded-card border border-line bg-surface p-3">
  <div
    data-testid="hint-body" aria-live="polite" aria-busy={hint ? !hint.done : false}
    class="max-h-[40dvh] min-h-16 overflow-y-auto whitespace-pre-wrap text-glance sm:text-glance-lg
           {hint?.failed ? 'text-danger' : 'text-hint'} {hint ? '' : 'italic text-muted'}"
  >{hint ? hint.text : "No hint yet."}</div>
  <div data-testid="hint-meta" class="mt-1 min-h-4 text-meta text-muted">{meta}</div>
  <div class="mt-2 flex flex-wrap items-center justify-between gap-2">
    <div role="group" aria-label="Hint style" title="Applies to the Hint button. Automatic hints use the session's style." class="flex gap-1">
      {#each HINT_STYLES as style (style)}
        <Chip testid="hint-style-{style}" label={style} pressed={app.hintMode === style} onclick={() => (app.hintStyle = style)}>
          <span class="lg:hidden" aria-hidden="true">{short[style]}</span><span class="hidden lg:inline" aria-hidden="true">{style}</span>
        </Chip>
      {/each}
    </div>
    <Button variant="hint" size="lg" testid="hint-button" disabled={!app.canAct} onclick={() => app.hint()}>
      Hint{#if media.wide}<Kbd>Space</Kbd>{/if}
    </Button>
  </div>
</section>
