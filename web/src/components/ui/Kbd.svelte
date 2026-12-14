<script lang="ts">
  let { children }: { children: import("svelte").Snippet } = $props();
</script>
<kbd class="rounded border border-line-strong bg-surface-2 px-1.5 font-mono text-meta text-muted">{@render children()}</kbd>
