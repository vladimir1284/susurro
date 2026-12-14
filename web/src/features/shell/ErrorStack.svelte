<script lang="ts">
  import { app } from "../../lib/store.svelte";
  // The last few errors the core sent, as `code: detail`. Replaced by newer ones; not dismissable yet.
</script>

{#if app.s.errors.length}
  <ul data-testid="errors" role="status" class="border-b border-danger bg-danger-soft px-4 py-2 text-small text-danger">
    {#each app.s.errors as error, i (i)}<li>{error.code}: {error.detail}</li>{/each}
  </ul>
{/if}
