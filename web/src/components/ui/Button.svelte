<script lang="ts">
  import type { Snippet } from "svelte";
  type Variant = "primary" | "hint" | "secondary" | "ghost" | "danger" | "danger-solid";
  type Size = "sm" | "md" | "lg";
  let {
    variant = "secondary", size = "md", loading = false, disabled = false,
    testid, onclick, children, type = "button", ...rest
  }: {
    variant?: Variant; size?: Size; loading?: boolean; disabled?: boolean; testid?: string;
    onclick?: (e: MouseEvent) => void; children: Snippet; type?: "button" | "submit";
    [k: string]: unknown;
  } = $props();

  const tone: Record<Variant, string> = {
    primary: "bg-accent-solid text-accent-on-solid border-transparent",
    hint: "bg-hint-solid text-hint-on-solid border-transparent",
    secondary: "bg-raised text-fg border-line-strong",
    ghost: "bg-transparent text-fg border-transparent",
    danger: "bg-transparent text-danger border-danger",
    "danger-solid": "bg-danger-solid text-danger-on-solid border-transparent",
  };
  const height: Record<Size, string> = { sm: "min-h-9", md: "min-h-target", lg: "min-h-13 text-lead" };
</script>

<button
  {type}
  data-testid={testid}
  disabled={disabled || loading}
  aria-busy={loading || undefined}
  {onclick}
  class="inline-flex items-center justify-center gap-2 rounded-control border px-4 font-medium
         hover:border-fg active:translate-y-px disabled:cursor-not-allowed disabled:opacity-40 {tone[variant]} {height[size]}"
  {...rest}
>
  {@render children()}
</button>
