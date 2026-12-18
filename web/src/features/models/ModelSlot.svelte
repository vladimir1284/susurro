<script lang="ts">
  // One model slot: what it is, whether it answers, and the "Connect" steps to
  // change it (spec 06). The core checks everything again; this only avoids
  // sending what it would refuse.
  import { untrack } from "svelte";
  import Button from "../../components/ui/Button.svelte";
  import Chip from "../../components/ui/Chip.svelte";
  import ConfirmDialog from "../../components/ui/ConfirmDialog.svelte";
  import Pill from "../../components/ui/Pill.svelte";
  import {
    declaredContext, describe, draftOf, draftProblems, humanCheck, payloadOf, payloadOfInfo, QUICK_FILL, REMOTE_REFUSAL,
    statusOf, STATUS_TEXT, type SlotDraft, type SlotId, type SlotInfo,
  } from "../../lib/models";
  import { app } from "../../lib/store.svelte";

  let { slot, title, purpose, locked }: { slot: SlotId; title: string; purpose: string; locked: boolean } = $props();

  const models = $derived(app.s.models);
  const info = $derived<SlotInfo | null>(models ? models[slot] : null);
  const check = $derived(app.s.checks?.find((r) => r.slot === slot));
  const status = $derived(statusOf(slot, models, app.s.checks));
  // Questions answered by the hint model have no result of their own to show.
  const shared = $derived(slot === "assistant" && info === null);

  // -- editing ---------------------------------------------------------------- //

  let editing = $state(false);
  let draft = $state<SlotDraft>(draftOf("llm", null));
  // Questions only: off means "use the hint model", which is no [assistant] at all.
  let separate = $state(false);
  let advanced = $state(false);
  let keyMode = $state<"keep" | "replace" | "remove">("keep");
  let keyText = $state("");
  let phase = $state<"idle" | "testing" | "tested" | "saving" | "saved" | "error">("idle");
  let message = $state("");
  let confirmRemote = $state(false);
  // Every remote endpoint the core named, not only this slot's: confirming covers them all.
  let remoteWhere = $state("");
  let seenModels = 0;
  let seenErrors = 0;
  // What the models were when Save was pressed: a `models` that only repeats
  // them (another console asked) is not the answer.
  let savedFrom = "";
  // Saving what is already in effect: the answer repeats it, and that is the answer.
  let unchanged = false;

  function open() {
    const current = models?.[slot] ?? null;
    draft = draftOf(slot, current, slot === "assistant" ? models?.llm : null);
    separate = slot !== "assistant" || current !== null;
    advanced = draft.backend === "fake" || (slot === "stt" && draft.backend === "whisper");
    keyMode = "keep";
    keyText = "";
    phase = "idle";
    message = "";
    editing = true;
  }

  // The typed key does not outlive the editor.
  function close() {
    keyMode = "keep";
    keyText = "";
    editing = false;
  }

  const kinds = $derived(
    slot === "stt"
      ? [
          { id: "whispercpp", label: "Network server (whisper.cpp)" },
          { id: "whisper", label: "Built into Susurro (faster-whisper)" },
        ]
      : [{ id: "openai", label: "A server on this machine or my network" }],
  );
  const needsUrl = $derived(slot === "stt" ? draft.backend === "whispercpp" : draft.backend === "openai");
  const isLlm = $derived(slot !== "stt" && draft.backend === "openai");

  function withKey(): SlotDraft {
    // Replace with nothing typed keeps the stored key: only Remove deletes it.
    const typed = keyText.trim();
    const apiKey = keyMode === "remove" ? "" : keyMode === "replace" && typed ? typed : undefined;
    return { ...draft, apiKey: slot === "stt" ? undefined : apiKey ?? draft.apiKey };
  }
  const issues = $derived(slot === "assistant" && !separate ? [] : draftProblems(slot, draft));
  const thisPayload = $derived(slot === "assistant" && !separate ? null : payloadOf(slot, withKey()));

  function test() {
    if (thisPayload === null) return;
    phase = "testing";
    app.checkModels({ [slot]: thisPayload });
  }
  // The answer to this editor's test.
  $effect(() => {
    if (phase === "testing" && !app.checking) phase = "tested";
  });
  const tested = $derived(phase === "tested" ? check : undefined);

  function slots(): { stt: unknown; llm: unknown; assistant: unknown } {
    const m = models!;
    return {
      stt: slot === "stt" ? thisPayload : payloadOfInfo("stt", m.stt),
      llm: slot === "llm" ? thisPayload : payloadOfInfo("llm", m.llm),
      assistant: slot === "assistant" ? thisPayload : m.assistant === null ? null : payloadOfInfo("assistant", m.assistant),
    };
  }

  function save(confirm = false) {
    if (!models || issues.length > 0) return;
    seenModels = app.modelsSeq;
    seenErrors = app.errorSeq;
    savedFrom = JSON.stringify(app.s.models);
    const sending = slots();
    const m = models;
    unchanged = JSON.stringify(sending) === JSON.stringify({
      stt: payloadOfInfo("stt", m.stt), llm: payloadOfInfo("llm", m.llm),
      assistant: m.assistant === null ? null : payloadOfInfo("assistant", m.assistant),
    });
    phase = "saving";
    message = "";
    app.saveModels(slots(), confirm);
  }

  // A save is answered with `models` (applied) or an error (refused).
  $effect(() => {
    const modelsSeq = app.modelsSeq;
    const errorSeq = app.errorSeq;
    untrack(() => {
      if (phase !== "saving") return;
      if (errorSeq !== seenErrors) {
        const last = app.s.errors.at(-1);
        if (last && last.detail.includes(REMOTE_REFUSAL)) {
          phase = "idle";
          remoteWhere = last.detail.split(REMOTE_REFUSAL).at(-1)!.replace(/^:\s*/, "") || remoteHost;
          confirmRemote = true;
        } else {
          phase = "error";
          message = last?.detail ?? "refused";
        }
      } else if (modelsSeq !== seenModels && (unchanged || JSON.stringify(app.s.models) !== savedFrom)) {
        phase = "saved";
        close();
      }
    });
  });

  const remoteHost = $derived.by(() => {
    try {
      return new URL(draft.baseUrl).host;
    } catch {
      return draft.baseUrl;
    }
  });
</script>

<section data-testid="slot-{slot}" aria-label={title} class="rounded-card border border-line bg-surface p-3">
  <div class="flex flex-wrap items-start gap-2">
    <div class="min-w-0 flex-1">
      <h3 class="text-body font-semibold">{title}</h3>
      <p class="text-meta text-muted">{purpose}</p>
    </div>
    <span data-testid="slot-status-{slot}" data-status={status}>
      <Pill tone={status === "ready" ? "ok" : status === "unavailable" ? "danger" : status === "warning" ? "warn" : "neutral"}>{STATUS_TEXT[status]}</Pill>
    </span>
  </div>

  <p class="mt-2 text-small" data-testid="slot-what-{slot}">{describe(slot, info)}</p>
  <p class="text-meta text-muted">
    {#if info}from {info.source === "overlay" ? "the console" : info.source === "toml" ? "core.toml" : "the defaults"}{/if}
    {#if info?.api_key_set} · key set ●{/if}
  </p>
  {#if info?.locality === "remote"}
    <p class="mt-1" data-testid="slot-remote-{slot}"><Pill tone="danger">remote: outside your network</Pill></p>
  {/if}
  {#if check && !editing && !shared}
    <p class="mt-1 text-small {check.status === 'fail' ? 'text-danger' : 'text-muted'}" data-testid="slot-check-{slot}">{humanCheck(check, info?.base_url)}</p>
    <details class="text-meta text-muted"><summary class="cursor-pointer">Details</summary><code class="break-all">{check.detail}</code></details>
  {/if}

  {#if !editing}
    <div class="mt-2">
      <Button testid="slot-edit-{slot}" disabled={locked || !models?.editable || !app.s.connected} onclick={open}>
        {info === null || info.backend === "fake" ? "Connect" : "Edit"}
      </Button>
    </div>
  {:else}
    <div class="mt-3 space-y-4 border-t border-line pt-3" data-testid="slot-editor-{slot}">
      {#if slot === "assistant"}
        <label class="flex items-center gap-2 text-small">
          <input type="checkbox" data-testid="assistant-same" checked={!separate} onchange={(e) => (separate = !e.currentTarget.checked)} />
          Use the same model as hints (recommended: one server, one cache)
        </label>
      {/if}

      {#if slot !== "assistant" || separate}
        <fieldset>
          <legend class="text-small font-medium">1 · Where is it running?</legend>
          <div class="mt-1 space-y-1">
            {#each kinds as kind (kind.id)}
              <label class="flex items-center gap-2 text-small">
                <input type="radio" name="kind-{slot}" value={kind.id} data-testid="kind-{slot}-{kind.id}" checked={draft.backend === kind.id} onchange={() => (draft.backend = kind.id)} />
                {kind.label}
              </label>
            {/each}
            {#if advanced}
              <label class="flex items-center gap-2 text-small">
                <input type="radio" name="kind-{slot}" value="fake" data-testid="kind-{slot}-fake" checked={draft.backend === "fake"} onchange={() => (draft.backend = "fake")} />
                Demo ({slot === "stt" ? "no real transcription" : "canned text"})
              </label>
            {/if}
          </div>
          {#if draft.backend === "whisper"}
            <p class="mt-1 text-meta text-hint">Runs in the core, so it must run on the machine that has the compute. Downloads the model on first start.</p>
          {/if}
        </fieldset>

        {#if needsUrl}
          <div>
            <label for="url-{slot}" class="block text-small font-medium">2 · Address</label>
            <input id="url-{slot}" data-testid="url-{slot}" bind:value={draft.baseUrl} inputmode="url" autocomplete="off" spellcheck="false"
              class="mt-1 min-h-target w-full rounded-control border border-line-strong bg-raised px-3 text-body" />
            {#if slot !== "stt"}
              <div class="mt-1 flex flex-wrap gap-1" role="group" aria-label="Common servers">
                {#each QUICK_FILL as fill (fill.url)}
                  <Chip testid="fill-{slot}-{fill.label.split(' ')[0].toLowerCase()}" pressed={draft.baseUrl === fill.url} onclick={() => (draft.baseUrl = fill.url)}>{fill.label}</Chip>
                {/each}
              </div>
              <p class="mt-1 text-meta text-muted">Shortcuts with each server's usual port; nothing scans your network. Newer llama.cpp builds may use another port: see <code>llama-server --help</code>.</p>
            {/if}
          </div>
        {/if}

        {#if isLlm}
          <div>
            <label for="model-{slot}" class="block text-small font-medium">Model</label>
            <input id="model-{slot}" data-testid="model-{slot}" bind:value={draft.model} autocomplete="off" spellcheck="false"
              class="mt-1 min-h-target w-full rounded-control border border-line-strong bg-raised px-3 text-body" />
            <p class="mt-1 text-meta text-muted">The name sent with each request. llama.cpp ignores it; Ollama and vLLM need the model's exact name. Testing shows the model the server reports.</p>
          </div>
        {/if}

        <button type="button" class="text-small text-accent" data-testid="advanced-{slot}" aria-expanded={advanced} onclick={() => (advanced = !advanced)}>
          {advanced ? "Hide advanced" : "Advanced"}
        </button>
        {#if advanced}
          <div class="space-y-3 rounded-control border border-line p-3">
            {#if isLlm}
              <div>
                <label for="temp-{slot}" class="block text-small font-medium">Temperature (0–2)</label>
                <input id="temp-{slot}" type="number" min="0" max="2" step="0.1" bind:value={draft.temperature} data-testid="temperature-{slot}"
                  class="mt-1 min-h-target w-28 rounded-control border border-line-strong bg-raised px-3 text-body" />
              </div>
              <div>
                <p class="text-small font-medium">API key</p>
                {#if info?.api_key_set && keyMode !== "replace"}
                  <p class="text-meta text-muted">{keyMode === "remove" ? "Will be removed on save." : "Key set ●"}</p>
                  <div class="mt-1 flex gap-2">
                    <Button size="sm" testid="key-replace-{slot}" onclick={() => (keyMode = "replace")}>Replace</Button>
                    <Button size="sm" variant="danger" testid="key-remove-{slot}" onclick={() => (keyMode = keyMode === "remove" ? "keep" : "remove")}>{keyMode === "remove" ? "Keep it" : "Remove"}</Button>
                  </div>
                {:else}
                  <input type="password" autocomplete="off" data-testid="key-{slot}" bind:value={keyText} oninput={() => (keyMode = keyText ? "replace" : "keep")}
                    placeholder="Only if the server asks for one"
                    class="mt-1 min-h-target w-full rounded-control border border-line-strong bg-raised px-3 text-body" />
                  <p class="mt-1 text-meta text-muted">Kept by the core, never shown again.</p>
                {/if}
              </div>
            {/if}
            {#if slot === "llm"}
              <div>
                <label for="ctx-{slot}" class="block text-small font-medium">Context (tokens)</label>
                <input id="ctx-{slot}" type="number" min="1" step="1024" bind:value={draft.contextTokens} data-testid="context-{slot}"
                  class="mt-1 min-h-target w-32 rounded-control border border-line-strong bg-raised px-3 text-body" />
                <p class="mt-1 text-meta text-muted">Set the same size you gave the server (<code>--ctx-size</code>): the core cannot ask it. It sizes the profile meter.</p>
                {#if declaredContext(draft.contextTokens) === null}
                  <p class="mt-1 text-meta text-muted" data-testid="context-undeclared-{slot}">Empty: not declared, so profiles have no size limit.</p>
                {/if}
              </div>
            {/if}
            {#if slot === "stt" && draft.backend === "whisper"}
              {#each [["model", "Model (empty: by language)"], ["device", "Device"], ["computeType", "Compute type"]] as [key, label] (key)}
                <div>
                  <label for="{key}-{slot}" class="block text-small font-medium">{label}</label>
                  <input id="{key}-{slot}" data-testid="{key}-{slot}" bind:value={draft[key as "model" | "device" | "computeType"]}
                    class="mt-1 min-h-target w-full rounded-control border border-line-strong bg-raised px-3 text-body" />
                </div>
              {/each}
            {/if}
          </div>
        {/if}
      {/if}

      {#if issues.length > 0}
        <ul class="list-disc pl-5 text-small text-danger" data-testid="slot-issues-{slot}">{#each issues as issue (issue)}<li>{issue}</li>{/each}</ul>
      {/if}

      <div class="flex flex-wrap items-center gap-2">
        {#if thisPayload !== null}
          <Button testid="slot-test-{slot}" disabled={issues.length > 0 || app.checking || !app.s.connected} loading={phase === "testing"} onclick={test}>3 · Test connection</Button>
        {/if}
        <Button variant="primary" testid="slot-save-{slot}" disabled={issues.length > 0 || phase === "saving" || !app.s.connected || locked} onclick={() => save()}>4 · Save</Button>
        <Button variant="ghost" testid="slot-cancel-{slot}" onclick={close}>Cancel</Button>
      </div>
      {#if tested}
        <p class="text-small {tested.status === 'fail' ? 'text-danger' : tested.status === 'warn' ? 'text-hint' : 'text-them'}" data-testid="slot-test-result-{slot}">
          {tested.status === "ok" ? "✓" : tested.status === "warn" ? "!" : "✕"} {humanCheck(tested, draft.baseUrl)}
          {#if tested.locality === "remote"}<span class="text-danger"> This server is outside your network.</span>{/if}
        </p>
        <details class="text-meta text-muted"><summary class="cursor-pointer">Details</summary><code class="break-all">{tested.detail}</code></details>
      {/if}
      {#if phase === "error"}<p class="text-small text-danger" role="alert" data-testid="slot-error-{slot}">{message}</p>{/if}
    </div>
  {/if}
</section>

<ConfirmDialog
  testid="confirm-remote-dialog-{slot}" open={confirmRemote} onclose={() => (confirmRemote = false)}
  title="Send the conversation outside your network?"
  body="This sends your call transcripts and profile text to {remoteWhere || remoteHost}, outside your network. Continue?"
  choices={[
    { label: "Send it there", variant: "danger-solid", run: () => save(true), testid: "confirm-remote" },
  ]}
/>
