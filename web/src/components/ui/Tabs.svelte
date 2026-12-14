<script lang="ts">
  // Accessible tab strip: roving tabindex, arrow keys, Home/End. The panel is the caller's.
  export interface TabItem { id: string; label: string; badge?: number }
  let { tabs, value = $bindable(), label, idPrefix = "tab" }: {
    tabs: TabItem[]; value: string; label: string; idPrefix?: string;
  } = $props();

  function onkeydown(event: KeyboardEvent) {
    const index = tabs.findIndex((t) => t.id === value);
    let next = index;
    if (event.key === "ArrowRight") next = (index + 1) % tabs.length;
    else if (event.key === "ArrowLeft") next = (index - 1 + tabs.length) % tabs.length;
    else if (event.key === "Home") next = 0;
    else if (event.key === "End") next = tabs.length - 1;
    else return;
    event.preventDefault();
    value = tabs[next].id;
    document.getElementById(`${idPrefix}-${value}`)?.focus();
  }
</script>

<div role="tablist" aria-label={label} class="flex border-b border-line" {onkeydown} tabindex="-1">
  {#each tabs as tab (tab.id)}
    <button
      type="button" role="tab" id="{idPrefix}-{tab.id}" data-testid="tab-{tab.id}"
      aria-selected={value === tab.id} aria-controls="{idPrefix}-panel"
      tabindex={value === tab.id ? 0 : -1}
      onclick={() => (value = tab.id)}
      class="min-h-target flex-1 border-b-2 px-3 text-small font-medium
             {value === tab.id ? 'border-accent text-fg' : 'border-transparent text-muted hover:text-fg'}"
    >
      {tab.label}{#if tab.badge}<span class="ml-1.5 rounded-pill bg-note-soft px-1.5 text-meta text-note">{tab.badge}</span>{/if}
    </button>
  {/each}
</div>
