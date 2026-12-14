<script lang="ts">
  // One input row. Enter sends; the field is cleared and keeps focus.
  import Button from "../../components/ui/Button.svelte";
  import { app } from "../../lib/store.svelte";

  const MAX = 2000;
  const COUNT_FROM = 1800;
  let { kind }: { kind: "note" | "ask" } = $props();

  let text = $state("");
  let input: HTMLInputElement;
  const copy = $derived(
    kind === "note"
      ? { placeholder: "Note to self…", button: "Add", label: "Note to self" }
      : { placeholder: "Ask about the call…", button: "Ask", label: "Question about the call" },
  );
  const pending = $derived(kind === "ask" ? app.s.asks.at(-1) : undefined);
  const busy = $derived(kind === "ask" && pending !== undefined && !pending.done);

  function submit(event: SubmitEvent) {
    event.preventDefault();
    const value = text.trim();
    if (!value || !app.canAct) return;
    if (kind === "note") app.addNote(value);
    else app.ask(value);
    text = "";
    input.focus();
  }
</script>

<form onsubmit={submit} class="flex items-center gap-2">
  <label class="sr-only" for="{kind}-input">{copy.label}</label>
  <input
    bind:this={input} bind:value={text} id="{kind}-input" data-testid="{kind}-input"
    maxlength={MAX} placeholder={copy.placeholder} disabled={!app.canAct} autocomplete="off"
    onkeydown={(e) => { if (e.key === "Escape") input.blur(); }}
    class="min-h-target min-w-0 flex-1 rounded-control border border-line-strong bg-raised px-3 text-body text-fg
           placeholder:text-muted disabled:opacity-40"
  />
  {#if text.length >= COUNT_FROM}<span class="text-meta text-muted" aria-live="polite">{text.length}/{MAX}</span>{/if}
  {#if busy && pending}
    <Button variant="danger" testid="ask-cancel" onclick={() => app.cancelAsk(pending.id)}>Cancel</Button>
  {/if}
  <Button variant="primary" type="submit" testid="{kind}-button" disabled={!app.canAct || !text.trim()}>{copy.button}</Button>
</form>
