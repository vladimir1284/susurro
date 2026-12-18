<script lang="ts">
  import { onMount } from "svelte";
  import ConfirmDialog from "./components/ui/ConfirmDialog.svelte";
  import Sheet from "./components/ui/Sheet.svelte";
  import AudioPanel from "./features/audio/AudioPanel.svelte";
  import HistoryList from "./features/history/HistoryList.svelte";
  import Review from "./features/history/Review.svelte";
  import Home from "./features/home/Home.svelte";
  import ProfileEditor from "./features/profiles/ProfileEditor.svelte";
  import ProfileList from "./features/profiles/ProfileList.svelte";
  import Live from "./features/live/Live.svelte";
  import ModelsScreen from "./features/models/ModelsScreen.svelte";
  import MenuSheet from "./features/live/MenuSheet.svelte";
  import StatusSheet from "./features/live/StatusSheet.svelte";
  import ErrorStack from "./features/shell/ErrorStack.svelte";
  import LinkBanner from "./features/shell/LinkBanner.svelte";
  import Shell from "./features/shell/Shell.svelte";
  import Catalog from "./Catalog.svelte";
  import { isLive } from "./lib/state";
  import { app } from "./lib/store.svelte";
  import { followSystem } from "./lib/theme";
  import { view } from "./lib/view.svelte";
  import { createWakeLock } from "./lib/wakelock";

  const live = $derived(isLive(app.s));
  let confirmStop = $state(false);
  const wake = createWakeLock();
  $effect(() => wake.hold(live));

  onMount(() => {
    app.start();
    const stopFollowing = followSystem();
    const popstate = () => { if (app.sheet !== null) app.sheetClosed(); };
    window.addEventListener("popstate", popstate);
    // Space asks for a hint, unless the user is typing somewhere.
    const keydown = (event: KeyboardEvent) => {
      if (event.code !== "Space" || event.repeat) return;
      const target = event.target as HTMLElement | null;
      if (target && target !== document.body) return;
      if (!app.canAct) return;
      event.preventDefault();
      app.hint();
    };
    window.addEventListener("keydown", keydown);
    return () => {
      stopFollowing();
      wake.dispose();
      window.removeEventListener("popstate", popstate);
      window.removeEventListener("keydown", keydown);
    };
  });

  // A live session shows the live screen, however it was reached (also on a reconnect mid-session).
  $effect(() => {
    if (live) view.go("/live");
    else if (view.route === "/live") view.go("/");
  });
  // Nothing of the live session is left open after it ends.
  $effect(() => {
    if (!live && app.sheet !== null && app.sheet !== "audio") app.sheetClosed();
  });

  const catalog = location.hash === "#/_catalog";
</script>

{#if import.meta.env.DEV && catalog}
  <Catalog />
{:else}
  <LinkBanner />
  <ErrorStack />
  {#if live}
    <Live onstop={() => (confirmStop = true)} />
  {:else}
    <Shell wide={(view.route === "/profiles" || view.route === "/history") && view.args.length > 0}>
      {#if view.route === "/profiles"}
        {#if view.args.length === 0}<ProfileList />
        {:else}{#key view.args.join("/")}<ProfileEditor args={view.args} />{/key}{/if}
      {:else if view.route === "/history"}
        {#if view.args.length === 0}<HistoryList />
        {:else}{#key view.args[0]}<Review id={view.args[0]} />{/key}{/if}
      {:else if view.route === "/models"}
        <ModelsScreen />
      {:else if view.route === "/audio"}
        <h2 class="mb-3 text-body font-semibold">Audio</h2>
        <AudioPanel />
      {:else}
        <Home />
      {/if}
    </Shell>
  {/if}

  <Sheet open={app.sheet === "menu"} title="More" onclose={() => app.closeSheet()} testid="sheet-menu"><MenuSheet onstop={() => { app.closeSheet(); confirmStop = true; }} /></Sheet>
  <Sheet open={app.sheet === "audio"} title="Audio &amp; speakers" onclose={() => app.closeSheet()} testid="sheet-audio">
    {#if app.sheet === "audio"}<AudioPanel managed />{/if}
  </Sheet>
  <Sheet open={app.sheet === "status"} title="Status" onclose={() => app.closeSheet()} testid="sheet-status"><StatusSheet /></Sheet>

  <ConfirmDialog
    testid="confirm-stop-dialog" open={confirmStop} onclose={() => (confirmStop = false)} title="Stop the session?"
    body="This cancels a hint or question in progress and closes the recording."
    choices={[{ label: "Stop", variant: "danger-solid", run: () => app.stop(), testid: "confirm-stop" }]}
  />
{/if}
