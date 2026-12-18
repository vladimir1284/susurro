<script lang="ts">
  // Where the models are, whether they answer, and changing them (spec 06).
  // The console does not start or stop model servers, download models or set
  // server flags: it says where they are, tests them, and points the core at them.
  import Banner from "../../components/ui/Banner.svelte";
  import Button from "../../components/ui/Button.svelte";
  import ConfirmDialog from "../../components/ui/ConfirmDialog.svelte";
  import { equivalentToml } from "../../lib/models";
  import { isLive } from "../../lib/state";
  import { app } from "../../lib/store.svelte";
  import ModelSlot from "./ModelSlot.svelte";

  const models = $derived(app.s.models);
  const live = $derived(isLive(app.s));
  let confirmReset = $state(false);
  let copied = $state(false);

  // Once per connection: `app.s` is a new object on every event, so the effect
  // must depend on the boolean, not on the state (it would ask on every event).
  const connected = $derived(app.s.connected);
  $effect(() => {
    if (connected) app.send({ type: "models.request" });
  });

  async function copy(text: string) {
    try {
      await navigator.clipboard.writeText(text);
      copied = true;
      setTimeout(() => (copied = false), 2000);
    } catch {
      // No clipboard over plain HTTP on the LAN: the text is selectable.
    }
  }
</script>

<div class="space-y-4" data-testid="models">
  <div class="flex flex-wrap items-center gap-2">
    <h2 class="flex-1 text-body font-semibold">Models</h2>
    <Button testid="models-test" disabled={!app.s.connected || !models} loading={app.checking} onclick={() => app.checkModels()}>Test models</Button>
  </div>

  {#if live}
    <Banner tone="warn" testid="models-live">Models can't change during a call: the prompt is already loaded in the model. Stop the session first.</Banner>
  {:else if models && !models.editable}
    <Banner testid="models-readonly">The core's configuration makes the models read-only here ([server] models_editable = false). Edit core.toml instead.</Banner>
  {/if}

  {#if !models}
    <p class="text-small text-muted" data-testid="models-loading">Asking the core…</p>
  {:else}
    <ModelSlot slot="stt" title="Speech" purpose="Turns both lanes into text." locked={live} />
    <ModelSlot slot="llm" title="Hints" purpose="Writes the hint when the other party stops, or when you ask." locked={live} />
    <ModelSlot slot="assistant" title="Questions & summaries" purpose="Answers typed questions and keeps notes on a long call." locked={live} />

    <p class="text-meta text-muted" data-testid="models-overlay">
      {#if models.overlay === "active"}Saved from the console: these override core.toml for the models.
      {:else if models.overlay === "off"}Changes from the console last until the core restarts ([server] models_overlay = false).
      {:else}As core.toml says. What you save here is kept apart from it, and core.toml is never written.{/if}
    </p>
    {#if models.overlay === "active"}
      <Button variant="ghost" testid="models-reset" disabled={live || !models.editable || !app.s.connected} onclick={() => (confirmReset = true)}>Reset to core.toml</Button>
    {/if}

    <details class="rounded-card border border-line bg-surface p-3" data-testid="models-toml">
      <summary class="cursor-pointer text-small font-medium">Equivalent core.toml</summary>
      <p class="mt-1 text-meta text-muted">The same settings as text, to put in the file if you prefer. Read-only; the core does not write it.</p>
      <pre class="mt-2 overflow-x-auto rounded-control bg-surface-2 p-2 text-meta" data-testid="models-toml-text">{equivalentToml(models)}</pre>
      <Button size="sm" testid="models-toml-copy" onclick={() => copy(equivalentToml(models!))}>{copied ? "Copied" : "Copy"}</Button>
    </details>
  {/if}
</div>

<ConfirmDialog
  testid="confirm-reset-dialog" open={confirmReset} onclose={() => (confirmReset = false)}
  title="Back to core.toml?" body="Back to what core.toml says. What was saved from the console is removed."
  choices={[{ label: "Reset", variant: "danger-solid", run: () => app.resetModels(), testid: "confirm-reset" }]}
/>
