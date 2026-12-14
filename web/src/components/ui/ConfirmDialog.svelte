<script lang="ts">
  import Button from "./Button.svelte";
  export interface Choice { label: string; variant?: "primary" | "secondary" | "danger-solid"; run: () => void; testid?: string }
  let { open, title, body, choices, onclose, testid = "confirm" }: {
    open: boolean; testid?: string; title: string; body?: string; choices: Choice[]; onclose: () => void;
  } = $props();
  let dialog: HTMLDialogElement;

  $effect(() => {
    if (open && !dialog.open) dialog.showModal();
    else if (!open && dialog.open) dialog.close();
  });
</script>

<dialog
  bind:this={dialog} aria-label={title} data-testid={testid}
  oncancel={(e) => { e.preventDefault(); onclose(); }}
  class="m-auto w-[min(92vw,26rem)] rounded-card border border-line bg-surface p-5 text-fg backdrop:bg-scrim"
>
  {#if open}
  <h2 class="text-body font-semibold">{title}</h2>
  {#if body}<p class="mt-2 text-small text-muted">{body}</p>{/if}
  <div class="mt-4 flex flex-col gap-2 sm:flex-row-reverse">
    {#each choices as choice (choice.label)}
      <Button variant={choice.variant ?? "secondary"} testid={choice.testid} onclick={() => { choice.run(); onclose(); }}>{choice.label}</Button>
    {/each}
    <Button variant="ghost" testid="confirm-cancel" onclick={onclose}>Cancel</Button>
  </div>
  {/if}
</dialog>
