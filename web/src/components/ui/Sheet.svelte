<script lang="ts">
  // A modal panel from the bottom on a phone, centred on a wide screen. A native
  // <dialog>: focus is trapped and returned, and Escape closes it.
  import type { Snippet } from "svelte";
  let { open, title, onclose, testid, children }: {
    open: boolean; title: string; onclose: () => void; testid?: string; children: Snippet;
  } = $props();
  let dialog: HTMLDialogElement;

  $effect(() => {
    if (open && !dialog.open) dialog.showModal();
    else if (!open && dialog.open) dialog.close();
  });
</script>

<dialog
  bind:this={dialog} data-testid={testid} aria-label={title}
  oncancel={(e) => { e.preventDefault(); onclose(); }}
  onclick={(e) => { if (e.target === dialog) onclose(); }}
  class="m-0 mt-auto max-h-[90dvh] w-full max-w-none overflow-y-auto rounded-t-card border border-line bg-surface p-0 text-fg
         backdrop:bg-scrim sm:m-auto sm:max-w-lg sm:rounded-card"
>
  <div class="sticky top-0 flex items-center justify-between border-b border-line bg-surface px-4 py-2">
    <h2 class="text-body font-semibold">{title}</h2>
    <button type="button" class="min-h-target min-w-target rounded-control px-3 text-muted hover:text-fg" aria-label="Close" onclick={onclose}>✕</button>
  </div>
  <div class="p-4 pb-[calc(1rem+env(safe-area-inset-bottom))]">{#if open}{@render children()}{/if}</div>
</dialog>
