<script lang="ts">
  let { pressed, onclick, disabled = false, title, label, testid, children }: {
    pressed: boolean; label?: string; onclick: () => void; disabled?: boolean; title?: string; testid?: string;
    children: import("svelte").Snippet;
  } = $props();
</script>

<button
  type="button" aria-pressed={pressed} {disabled} {title} aria-label={label} data-testid={testid} {onclick}
  class="min-h-9 rounded-pill border px-3 text-small disabled:cursor-not-allowed disabled:opacity-40
         {pressed ? 'border-hint bg-hint-soft text-hint' : 'border-line text-muted hover:text-fg'}"
>{@render children()}</button>
