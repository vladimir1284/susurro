<script lang="ts">
  let { options, value, label, disabled = false, onchange, testid }: {
    options: { id: string; label: string }[]; value: string; label: string; disabled?: boolean;
    onchange: (id: string) => void; testid?: string;
  } = $props();
</script>

<div role="radiogroup" aria-label={label} data-testid={testid} class="inline-flex rounded-control border border-line-strong p-0.5">
  {#each options as option (option.id)}
    <button
      type="button" role="radio" aria-checked={value === option.id} {disabled}
      data-testid="{testid}-{option.id}"
      onclick={() => onchange(option.id)}
      class="min-h-9 rounded-[0.5rem] px-3 text-small disabled:cursor-not-allowed disabled:opacity-40
             {value === option.id ? 'bg-accent-solid text-accent-on-solid' : 'text-muted hover:text-fg'}"
    >{option.label}</button>
  {/each}
</div>
