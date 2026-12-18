<script lang="ts">
  import Button from "../../components/ui/Button.svelte";
  import ConfirmDialog from "../../components/ui/ConfirmDialog.svelte";
  import SegmentedControl from "../../components/ui/SegmentedControl.svelte";
  import { notesSpan } from "../../lib/notes-export";
  import { estimateTokens } from "../../lib/profile-size";
  import { describe, statusOf, STATUS_TEXT } from "../../lib/models";
  import { laneHealth, linkText } from "../../lib/state";
  import { app } from "../../lib/store.svelte";
  import { view } from "../../lib/view.svelte";
  import NotesExport from "./notes-export-action";

  const s = $derived(app.s);
  const canStart = $derived(s.connected && app.profile !== null && s.session !== "live");
  const recordValue = $derived(app.recordChoice ?? (s.recordDefault));
  const lastNotes = $derived(s.notes);
  let confirmStart = $state(false);

  function start() {
    // Starting forgets the last session's notes (D7): offer to export them first.
    if (lastNotes.length > 0 && !app.notesExported) confirmStart = true;
    else app.startSession();
  }

  // One row per model slot: what it is, and what the last test or session found.
  const rows = $derived.by(() => {
    const m = s.models;
    const out = [];
    for (const [id, label] of [["stt", "Speech"], ["llm", "Hints"], ["assistant", "Questions"]] as const) {
      const info = m ? m[id] : null;
      const check = s.checks?.find((r) => r.slot === (id === "assistant" && info === null ? "llm" : id));
      let status = statusOf(id, m, s.checks);
      // A session already tried the hint model: that counts as a test.
      if (!check && id !== "stt" && (id === "llm" || info === null) && s.llm !== "unknown" && status === "not-tested") {
        status = s.llm === "ready" ? "ready" : "unavailable";
      }
      if (!check && id === "stt" && s.stt === "loading") status = "not-tested";
      const what = m ? describe(id, info) : "";
      const text = id === "stt" && s.stt === "loading" ? "loading speech model…" : STATUS_TEXT[status];
      out.push({ id, label, ok: status === "ready", bad: status === "unavailable", what, text });
    }
    return out;
  });
  const lanes = $derived(
    s.devices === null
      ? null
      : (["mic", "far"] as const).map((lane) => ({ lane, health: laneHealth({ devices: s.devices, levels: app.levels }, lane) })),
  );
</script>

<div class="space-y-5">
  {#if lastNotes.length > 0}
    <section data-testid="last-session" aria-label="Last session" class="rounded-card border border-line bg-surface p-3">
      <h2 class="text-small font-semibold">Last session</h2>
      <p class="text-small text-muted">{lastNotes.length} {lastNotes.length === 1 ? "note" : "notes"} · {notesSpan(lastNotes)}. Private; not sent to the model.</p>
      <div class="mt-2 flex gap-2">
        <Button testid="last-export" onclick={() => NotesExport(lastNotes)}>Export .md</Button>
        <Button testid="last-dismiss" variant="ghost" onclick={() => app.clearNotes()}>Dismiss</Button>
      </div>
    </section>
  {/if}

  <section aria-label="Profile">
    <label for="profile" class="block text-small font-medium">Profile</label>
    <select
      id="profile" data-testid="profile" bind:value={app.profileId} disabled={!s.connected}
      class="mt-1 min-h-target w-full rounded-control border border-line-strong bg-raised px-3 text-body"
    >
      <option value="">Choose a profile…</option>
      {#each s.profiles as profile (profile.id)}<option value={profile.id}>{profile.label}</option>{/each}
    </select>
    <div class="mt-1 flex items-center gap-2">
      <p data-testid="profile-meta" class="flex-1 text-small text-muted">
        {#if app.profile}{app.profile.language} · {app.profile.mode}{#if app.profile.chars !== undefined} · ≈ {estimateTokens(app.profile.chars).toLocaleString("en-US")} tokens (estimate){/if}{/if}
      </p>
      <Button size="sm" variant="ghost" testid="edit" disabled={!app.profile} onclick={() => app.profile && view.go("/profiles", [app.profile.id])}>Edit</Button>
      <Button size="sm" variant="ghost" testid="new" onclick={() => view.go("/profiles", ["new"])}>New</Button>
    </div>
    {#if s.profiles.length === 0 && s.connected}
      <div data-testid="first-run" class="mt-3 rounded-card border border-line bg-surface p-3 text-small">
        <p class="font-medium">1 · Create a profile</p>
        <p class="text-muted">A profile tells Susurro who you are and what the call is about.</p>
        <div class="mt-2"><Button variant="primary" testid="first-profile" onclick={() => view.go("/profiles", ["new"])}>Create a profile</Button></div>
      </div>
    {/if}
  </section>

  <section aria-label="Readiness" class="space-y-1">
    <div class="flex items-center gap-2">
      <h2 class="flex-1 text-small font-medium">Readiness</h2>
      <Button size="sm" variant="ghost" testid="ready-test" disabled={!s.connected || s.session === "live"} loading={app.checking} onclick={() => app.checkModels()}>Test models</Button>
      <Button size="sm" variant="ghost" testid="ready-models" onclick={() => view.go("/models")}>Models</Button>
    </div>
    <ul class="divide-y divide-line rounded-card border border-line bg-surface">
      {#each rows as row (row.id)}
        <li data-testid="ready-{row.id}" class="flex flex-wrap items-center gap-x-2 px-3 py-2 text-small">
          <span aria-hidden="true" class={row.ok ? "text-them" : row.bad ? "text-danger" : "text-muted"}>{row.ok ? "✓" : row.bad ? "✕" : "○"}</span>
          <span class="w-20 text-muted">{row.label}</span><span class={row.bad ? "text-danger" : ""}>{row.text}</span>
          {#if row.what}<span class="basis-full pl-7 text-meta text-muted sm:basis-auto sm:pl-0">· {row.what}</span>{/if}
        </li>
      {/each}
      <li class="flex items-center gap-2 px-3 py-2 text-small">
        <span aria-hidden="true" class="text-muted">♪</span><span class="w-20 text-muted">Audio</span>
        {#if lanes}
          <span data-testid="ready-audio">{lanes.map((l) => `${l.lane}: ${l.health.problem ?? l.health.status}`).join(" · ")}</span>
          <button type="button" class="ml-auto min-h-target px-2 text-accent" onclick={() => view.go("/audio")}>Check</button>
        {:else}<span class="text-muted">lanes come from susurro-capture</span>{/if}
      </li>
    </ul>
  </section>

  <section aria-label="Record" class="space-y-1">
    <h2 class="text-small font-medium">Record</h2>
    <SegmentedControl
      label="What to record" testid="record" value={recordValue} disabled={!s.connected || !s.recordFromConsole}
      options={[{ id: "off", label: "off" }, { id: "transcript", label: "transcript" }, { id: "audio", label: "audio" }]}
      onchange={(id) => app.setRecording(id as "off" | "transcript" | "audio")}
    />
    <p class="text-meta text-muted" data-testid="record-help">
      {#if !s.recordFromConsole}Fixed by the core's configuration: {s.recordDefault}.
      {:else if recordValue === "audio"}Audio is about 230 MB per hour (arithmetic: 2 lanes × 16 kHz × 16 bit).
      {:else}What this session writes to disk. Audio of other people is recorded only if you choose it.{/if}
    </p>
  </section>

  <div class="[&>button]:w-full">
    <Button variant="primary" size="lg" testid="start" disabled={!canStart} onclick={start}>Start</Button>
  </div>
  {#if !s.connected}<p class="text-small text-danger">{linkText(s, app.token !== "")}</p>{/if}
</div>

<ConfirmDialog
  testid="confirm-start-dialog" open={confirmStart} onclose={() => (confirmStart = false)}
  title="Start a new session?" body="Your notes from the last session will be removed. Export them first?"
  choices={[
    { label: "Export & start", variant: "primary", run: () => { NotesExport(lastNotes); app.startSession(); }, testid: "start-export" },
    { label: "Start anyway", variant: "danger-solid", run: () => app.startSession(), testid: "start-anyway" },
  ]}
/>
