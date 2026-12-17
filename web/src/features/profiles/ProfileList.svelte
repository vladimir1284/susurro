<script lang="ts">
  import Button from "../../components/ui/Button.svelte";
  import { app } from "../../lib/store.svelte";
  import { view } from "../../lib/view.svelte";
  import SizeMeter from "./SizeMeter.svelte";

  const sorted = $derived([...app.s.profiles].sort((a, b) => a.label.localeCompare(b.label)));
  // Deleting takes two presses: the first arms it, the second sends it.
  let armed = $state<string | null>(null);

  function remove(id: string) {
    if (armed === id) {
      armed = null;
      app.deleteProfile(id);
    } else armed = id;
  }
</script>

<div class="space-y-4">
  <div class="flex items-center justify-between">
    <h2 class="text-body font-semibold">Profiles</h2>
    <Button variant="primary" testid="profile-new" onclick={() => view.go("/profiles", ["new"])}>+ New</Button>
  </div>

  {#if sorted.length === 0}
    <div data-testid="profiles-empty" class="rounded-card border border-line bg-surface p-5 text-center">
      <p class="text-body">No profiles yet.</p>
      <p class="mt-1 text-small text-muted">A profile tells Susurro who you are and what the call is about.</p>
      <div class="mt-3 [&>button]:w-full sm:[&>button]:w-auto"><Button variant="primary" onclick={() => view.go("/profiles", ["new"])}>Create your first profile</Button></div>
    </div>
  {/if}

  <ul class="space-y-3">
    {#each sorted as profile (profile.id)}
      <li data-testid="profile-card" data-id={profile.id} class="rounded-card border border-line bg-surface p-3">
        <h3 class="text-body font-medium">{profile.label}</h3>
        <p class="text-small text-muted">{profile.language} · {profile.mode}</p>
        {#if profile.chars !== undefined}<div class="mt-1"><SizeMeter chars={profile.chars} budget={app.s.budgetChars} compact /></div>{/if}
        <div class="mt-2 flex flex-wrap gap-2">
          <Button testid="profile-edit-{profile.id}" onclick={() => view.go("/profiles", [profile.id])}>Edit</Button>
          <Button testid="profile-duplicate-{profile.id}" variant="ghost" onclick={() => view.go("/profiles", ["new", profile.id])}>Duplicate</Button>
          <Button testid="profile-delete-{profile.id}" variant={armed === profile.id ? "danger-solid" : "danger"} onclick={() => remove(profile.id)}>
            {armed === profile.id ? "Delete?" : "Delete"}
          </Button>
        </div>
        {#if armed === profile.id}
          <p class="mt-1 text-meta text-danger" data-testid="profile-delete-warning">This removes the file profiles/{profile.id}.json. It can't be undone.</p>
        {/if}
      </li>
    {/each}
  </ul>
</div>
