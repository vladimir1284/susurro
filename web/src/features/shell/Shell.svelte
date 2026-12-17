<script lang="ts">
  // Frame of the "prepare" screens: app bar, navigation (bottom bar on a phone,
  // left rail wide), content.
  import type { Snippet } from "svelte";
  import RemoteModelPill from "../../components/RemoteModelPill.svelte";
  import Pill from "../../components/ui/Pill.svelte";
  import SegmentedControl from "../../components/ui/SegmentedControl.svelte";
  import { applyTheme, savedTheme, type ThemeChoice } from "../../lib/theme";
  import { app } from "../../lib/store.svelte";
  import { view, type Route } from "../../lib/view.svelte";

  let { children, wide = false }: { children: Snippet; wide?: boolean } = $props();
  let theme = $state<ThemeChoice>(savedTheme());
  const nav: { route: Route; label: string; icon: string }[] = [
    { route: "/", label: "Home", icon: "⌂" },
    { route: "/profiles", label: "Profiles", icon: "☰" },
    { route: "/history", label: "Sessions", icon: "◷" },
    { route: "/audio", label: "Audio", icon: "♪" },
    { route: "/models", label: "Models", icon: "◈" },
  ];
</script>

<div class="flex min-h-dvh flex-col bg-canvas text-fg sm:flex-row">
  <nav aria-label="Main" class="order-last flex border-t border-line bg-surface pb-[env(safe-area-inset-bottom)] sm:order-first sm:w-40 sm:flex-col sm:border-r sm:border-t-0 sm:pt-2">
    {#each nav as item (item.route)}
      <button
        type="button" data-testid="nav-{item.label.toLowerCase()}" aria-current={view.route === item.route ? "page" : undefined}
        onclick={() => view.go(item.route)}
        class="flex min-h-target min-w-0 flex-1 flex-col items-center justify-center gap-0.5 px-1 py-1 text-meta sm:flex-none sm:flex-row sm:justify-start sm:gap-2 sm:px-3 sm:text-small
               {view.route === item.route ? 'font-semibold text-accent' : 'text-muted hover:text-fg'}"
      ><span aria-hidden="true">{item.icon}</span>{item.label}</button>
    {/each}
  </nav>
  <div class="flex min-w-0 flex-1 flex-col">
    <header class="flex min-h-14 items-center gap-2 border-b border-line bg-surface px-4">
      <h1 class="text-body font-semibold">Susurro</h1>
      <Pill testid="session-pill">{app.s.session}</Pill>
      <RemoteModelPill />
      <span class="flex-1"></span>
      <SegmentedControl
        label="Theme" testid="theme" value={theme}
        options={[{ id: "system", label: "Auto" }, { id: "light", label: "Light" }, { id: "dark", label: "Dark" }]}
        onchange={(id) => { theme = id as ThemeChoice; applyTheme(theme); }}
      />
    </header>
    <main class="mx-auto w-full flex-1 p-4 {wide ? 'max-w-5xl' : 'max-w-2xl'}">{@render children()}</main>
  </div>
</div>
