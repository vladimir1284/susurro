<script lang="ts">
  // Always on screen while a model server outside this machine's networks is in
  // use: it receives the transcript and the profile (spec 06, D9).
  import Pill from "./ui/Pill.svelte";
  import { remoteHosts } from "../lib/models";
  import { app } from "../lib/store.svelte";

  const hosts = $derived(remoteHosts(app.s.models));
</script>

{#if hosts.length > 0}
  <span data-testid="remote-pill" title="Model server outside your network: it receives the transcript and the profile">
    <Pill tone="danger" dot>remote model: {hosts.join(", ")}</Pill>
  </span>
{/if}
