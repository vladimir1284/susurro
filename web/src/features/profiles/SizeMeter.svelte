<script lang="ts">
  // How much of the model's room a profile takes. Characters are exact; tokens
  // are an estimate and say so. The bar needs the core's budget (an estimate
  // too); without it only the numbers are shown.
  import { estimateTokens, sizeLevel, type SizeLevel } from "../../lib/profile-size";

  let { chars, budget = null, compact = false }: { chars: number; budget?: number | null; compact?: boolean } = $props();

  const level = $derived<SizeLevel>(sizeLevel(chars, budget));
  const share = $derived(budget && budget > 0 ? Math.min(1, chars / budget) : 0);
  const bar = { neutral: "bg-accent", warn: "bg-hint", danger: "bg-danger" } as const;
  const text = { neutral: "text-muted", warn: "text-hint", danger: "text-danger" } as const;
</script>

<div data-testid="size-meter" data-level={level}>
  <p class="text-small {text[level]}">
    ≈ {estimateTokens(chars).toLocaleString("en-US")} tokens{#if !compact}{" "}(estimate) · {chars.toLocaleString("en-US")} characters{/if}
  </p>
  {#if budget && budget > 0}
    <div class="mt-1 h-2 w-full overflow-hidden rounded-pill border border-line bg-surface-2" role="meter"
         aria-label="Share of the room for profiles" aria-valuemin="0" aria-valuemax="100" aria-valuenow={Math.round((chars / budget) * 100)}>
      <div class="h-full {bar[level]}" style="width:{share * 100}%"></div>
    </div>
  {/if}
  {#if !compact && level === "warn"}
    <p class="mt-1 text-meta text-hint" data-testid="size-warn">Large profile: long calls will have less room for the conversation and its summaries.</p>
  {:else if !compact && level === "danger"}
    <p class="mt-1 text-meta text-danger" data-testid="size-danger">
      Too large for the declared context: the model server may cut the prompt without saying so.
    </p>
  {/if}
</div>
