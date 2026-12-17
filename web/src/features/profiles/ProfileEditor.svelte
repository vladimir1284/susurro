<script lang="ts">
  // Create, edit and duplicate a profile. Fields are filled once per profile
  // loaded, never rewritten by later events (the cursor must not jump), and
  // stay disabled until it has arrived (typing before used to be overwritten).
  import { onMount, untrack } from "svelte";
  import Button from "../../components/ui/Button.svelte";
  import Chip from "../../components/ui/Chip.svelte";
  import ConfirmDialog from "../../components/ui/ConfirmDialog.svelte";
  import SegmentedControl from "../../components/ui/SegmentedControl.svelte";
  import type { ProfileFull } from "../../lib/protocol";
  import {
    preambleChars, problems, sameDraft, SECTIONS, slugify, validId, type Draft, type SectionKey,
  } from "../../lib/profile-size";
  import { app } from "../../lib/store.svelte";
  import { view } from "../../lib/view.svelte";
  import SizeMeter from "./SizeMeter.svelte";
  import { BLANK, TEMPLATES, type Template } from "./templates";

  let { args: argsProp }: { args: string[] } = $props();

  // #/profiles/<id> edits; #/profiles/new starts blank; #/profiles/new/<id> copies <id>.
  // The screen is keyed on its arguments, so they are read once.
  const args = untrack(() => [...argsProp]);
  const startedNew = args[0] === "new";
  const sourceId = startedNew ? args[1] : args[0];

  // A new profile becomes an existing one once saved, without leaving the screen.
  let isNew = $state(startedNew);
  let label = $state("");
  let language = $state("en");
  let mode = $state("conversational");
  let sections = $state<Record<SectionKey, string>>({ resume: "", role: "", notes: "" });
  let template = $state<Template>(BLANK);
  // What the form held when it was filled or last saved: the reference for "changed".
  let baseline = $state<Draft | null>(startedNew && !sourceId ? { label: "", language: "en", mode: "conversational", context: {} } : null);
  let status = $state<{ kind: "idle" | "saving" | "saved" | "error"; text: string }>({ kind: "idle", text: "" });
  let savedId = $state<string | null>(startedNew ? null : args[0]);
  let confirmLeave = $state<null | (() => void)>(null);

  const loaded = $derived(baseline !== null);
  const source = $derived(app.s.editing && app.s.editing.id === sourceId ? app.s.editing : null);
  const draft = $derived<Draft>({ label, language, mode, context: { ...sections } });
  const dirty = $derived(baseline !== null && !sameDraft(draft, baseline));
  const issues = $derived(problems(draft));
  const chars = $derived(preambleChars(draft.context));
  const canSave = $derived(loaded && dirty && issues.length === 0 && app.s.connected && status.kind !== "saving");

  function fill(profile: ProfileFull) {
    label = startedNew ? `${profile.label} (copy)` : profile.label;
    language = profile.language;
    mode = profile.mode;
    sections = { resume: profile.context.resume ?? "", role: profile.context.role ?? "", notes: profile.context.notes ?? "" };
    // A copy is new: it has not been saved, so it starts out changed.
    baseline = startedNew
      ? { label: "", language: profile.language, mode: profile.mode, context: {} }
      : { label, language, mode, context: { ...sections } };
  }

  let filledFrom: ProfileFull | null = null;
  $effect(() => {
    const incoming = source;
    if (!incoming || incoming === filledFrom || baseline !== null) return;
    filledFrom = incoming;
    untrack(() => fill(incoming));
  });

  onMount(() => {
    if (sourceId) app.requestProfile(sourceId);
    // Ask before leaving with unsaved changes (buttons and the back button).
    view.guard = { dirty: () => dirty, blocked: (proceed) => (confirmLeave = proceed) };
    return () => { view.guard = null; };
  });

  // The exact text the model would get, from the core, after a pause in typing.
  let timer: ReturnType<typeof setTimeout> | undefined;
  $effect(() => {
    const context = { ...sections };
    if (baseline === null) return;
    clearTimeout(timer);
    timer = setTimeout(() => app.previewProfile(context), 400);
    return () => clearTimeout(timer);
  });

  function applyTemplate(next: Template) {
    template = next;
    if (!dirty || (!label && !sections.resume && !sections.role && !sections.notes)) mode = next.mode;
  }

  let waitingFor = 0;
  let errorsAtSave = 0;
  // The codes a refused profile.save comes back with. Other errors reach every
  // console (the recognizer failing, a lane lost) and say nothing about the save.
  const SAVE_REFUSALS = new Set(["bad_request", "bad_transition", "malformed_message", "protocol_error"]);
  function save() {
    if (!canSave) return;
    const id = savedId ?? slugify(label, app.s.profiles.map((p) => p.id));
    if (!validId(id)) {
      status = { kind: "error", text: `"${id}" is not a valid file name.` };
      return;
    }
    const context: Record<string, string> = {};
    for (const { key } of SECTIONS) if (sections[key].trim()) context[key] = sections[key];
    waitingFor = app.listingSeq;
    errorsAtSave = app.errorSeq;
    status = { kind: "saving", text: "saving…" };
    savedId = id;
    app.saveProfile(id, { label, language, mode, context });
  }

  // The listing that follows a save is its acknowledgement; an error is its refusal.
  $effect(() => {
    const listing = app.listingSeq;
    const errors = app.errorSeq;
    if (status.kind !== "saving") return;
    untrack(() => {
      const last = app.s.errors.at(-1);
      if (errors !== errorsAtSave && last && SAVE_REFUSALS.has(last.code)) {
        status = { kind: "error", text: last.detail || "could not save" };
        if (isNew) savedId = null;
      } else if (listing !== waitingFor) {
        // An error broadcast while saving (a recognizer or audio fault) is not
        // about the save, so the listing still acknowledges it.
        status = { kind: "saved", text: "saved" };
        baseline = { label, language, mode, context: { ...sections } };
        app.profileId = savedId ?? app.profileId; // saving chooses it for the next Start
        if (isNew && savedId) {
          isNew = false;
          view.replaceUrl("/profiles", [savedId]);
        }
      }
    });
  });

  function back() { view.go("/profiles"); }
  const modes = ["conversational", "technical", "business"] as const;
  const short = { conversational: "talk", technical: "tech", business: "biz" } as const;
</script>

<div class="space-y-4" data-testid="editor" data-loaded={loaded}>
  <div class="sticky top-0 z-10 -mx-4 flex items-center gap-2 border-b border-line bg-canvas px-4 py-2">
    <Button variant="ghost" testid="editor-close" onclick={back}>← Back</Button>
    <h2 class="flex-1 truncate text-body font-semibold">{isNew ? "New profile" : "Edit profile"}</h2>
    <span data-testid="editor-status" data-state={status.kind} role="status" class="text-small {status.kind === 'error' ? 'text-danger' : 'text-muted'}">{status.text}</span>
    <Button variant="primary" testid="editor-save" disabled={!canSave} onclick={save}>Save</Button>
  </div>

  {#if !loaded}<p class="text-small text-muted" data-testid="editor-loading">Loading the profile…</p>{/if}

  <div class="grid gap-6 lg:grid-cols-2">
    <div class="space-y-4">
      {#if startedNew && isNew && !sourceId}
        <div>
          <p class="text-small font-medium">Start from</p>
          <div class="mt-1 flex flex-wrap gap-1" role="group" aria-label="Starting point">
            {#each TEMPLATES as t (t.id)}
              <Chip testid="template-{t.id}" pressed={template.id === t.id} onclick={() => applyTemplate(t)}>{t.name}</Chip>
            {/each}
          </div>
        </div>
      {/if}

      <div>
        <label for="editor-label" class="block text-small font-medium">Label</label>
        <input id="editor-label" data-testid="editor-label" bind:value={label} disabled={!loaded} placeholder={template.labelHint}
          class="mt-1 min-h-target w-full rounded-control border border-line-strong bg-raised px-3 text-body placeholder:text-muted disabled:opacity-50" />
        <p class="mt-1 text-meta text-muted">The name in the picker. You can change it whenever you like.</p>
      </div>

      {#if !isNew}
        <p class="text-meta text-muted" data-testid="editor-file">File: profiles/{savedId}.json (read-only)</p>
      {/if}

      <div class="flex flex-wrap items-start gap-4">
        <div>
          <p class="text-small font-medium">Language</p>
          <SegmentedControl label="Language" testid="editor-language" value={language} disabled={!loaded}
            options={[{ id: "en", label: "en" }, { id: "es", label: "es" }]} onchange={(id) => (language = id)} />
          <p class="mt-1 max-w-56 text-meta text-muted">What the speech recognizer listens for. If it differs from what is spoken, the transcript comes out wrong.</p>
        </div>
        <div>
          <p class="text-small font-medium">Default hint style</p>
          <div role="radiogroup" aria-label="Default hint style" data-testid="editor-mode" class="mt-0 flex gap-1">
            {#each modes as m (m)}
              <button type="button" role="radio" aria-checked={mode === m} aria-label={m} disabled={!loaded} data-testid="editor-mode-{m}" onclick={() => (mode = m)}
                class="min-h-9 rounded-pill border px-3 text-small disabled:opacity-50 {mode === m ? 'border-hint bg-hint-soft text-hint' : 'border-line text-muted hover:text-fg'}">
                <span class="lg:hidden" aria-hidden="true">{short[m]}</span><span class="hidden lg:inline" aria-hidden="true">{m}</span>
              </button>
            {/each}
          </div>
          <p class="mt-1 max-w-64 text-meta text-muted">Technical hints are longer: approach and code. Each hint can still change it with the chips.</p>
        </div>
      </div>

      {#each SECTIONS as section (section.key)}
        <div>
          <label for="editor-{section.key}" class="block text-small font-medium">{section.label}</label>
          <textarea id="editor-{section.key}" data-testid="editor-{section.key}" bind:value={sections[section.key]} disabled={!loaded} rows="6"
            placeholder={template.placeholders[section.key]}
            class="mt-1 w-full rounded-control border border-line-strong bg-raised p-3 text-body placeholder:text-muted disabled:opacity-50"></textarea>
          <p class="text-meta text-muted">{section.help}</p>
        </div>
      {/each}
      <p class="text-meta text-muted">Names and technical terms you write here also help the speech recognizer spell them right.</p>

      {#if issues.length && dirty}
        <ul class="text-small text-danger" data-testid="editor-issues">{#each issues as issue (issue)}<li>{issue}</li>{/each}</ul>
      {/if}
    </div>

    <div class="space-y-4">
      <section aria-label="Size of the profile" class="rounded-card border border-line bg-surface p-3">
        <h3 class="text-small font-medium">Size of what the model reads first</h3>
        <SizeMeter {chars} budget={app.s.budgetChars} />
      </section>
      <details open class="rounded-card border border-line bg-surface p-3" data-testid="preview">
        <summary class="min-h-target cursor-pointer py-2 text-small font-medium">What the model sees (preview)</summary>
        <p class="text-meta text-muted" data-testid="preview-state">{app.previewsPending > 0 ? "updating…" : "exact text, as the core builds it"}</p>
        <pre data-testid="preview-text" class="mt-2 max-h-96 overflow-auto whitespace-pre-wrap font-mono text-meta">{app.s.preamble?.text ?? ""}</pre>
      </details>
    </div>
  </div>
</div>

<ConfirmDialog
  testid="confirm-discard-dialog" open={confirmLeave !== null} onclose={() => (confirmLeave = null)}
  title="Discard changes?" body="This profile has changes that are not saved."
  choices={[{ label: "Discard", variant: "danger-solid", testid: "confirm-discard", run: () => { const go = confirmLeave; confirmLeave = null; baseline = draft; go?.(); } }]}
/>
