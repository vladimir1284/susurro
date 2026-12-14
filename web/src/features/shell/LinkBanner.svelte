<script lang="ts">
  import Banner from "../../components/ui/Banner.svelte";
  import { linkText } from "../../lib/state";
  import { app } from "../../lib/store.svelte";
</script>

{#if !app.s.connected}
  <span data-testid="link-pill">
    <Banner tone="danger">{linkText(app.s, app.token !== "")}</Banner>
  </span>
{/if}
