<script lang="ts">
  import { tick } from "svelte";
  import { app } from "../../lib/store.svelte";

  const context = $derived(app.s.context);
  let thread: HTMLDivElement;

  // Stay at the end while the reader is there.
  $effect(() => {
    void app.s.asks.length;
    void app.s.asks.at(-1)?.text;
    const near = thread.scrollHeight - thread.scrollTop - thread.clientHeight < 40;
    if (near) void tick().then(() => { thread.scrollTop = thread.scrollHeight; });
  });
</script>

<div class="flex min-h-0 flex-1 flex-col">
  {#if context && (context.notes > 0 || context.compacting || context.omitted)}
    <p
      data-testid="context-pill"
      class="px-3 pt-2 text-meta {context.omitted ? 'text-danger' : 'text-muted'}"
      title={context.omitted
        ? "Summarizing has fallen behind: questions are not seeing the oldest unsummarized lines."
        : "The oldest part of the call is summarized into notes; questions see notes plus the recent transcript word for word."}
    >
      {#if context.notes > 0}Answers use {context.notes} {context.notes === 1 ? "summary" : "summaries"} of the earlier call.{/if}
      {#if context.compacting} summarizing…{/if}
      {#if context.omitted} Summarizing fell behind: answers don't see the oldest unsummarized lines.{/if}
    </p>
  {/if}
  <div bind:this={thread} data-testid="ask-thread" class="min-h-0 flex-1 space-y-3 overflow-y-auto px-3 py-2">
    {#each app.s.asks as ask (ask.id)}
      <div data-testid="ask" data-state={ask.failed ? "error" : ask.done ? "done" : "writing"}>
        <p class="text-small text-muted">Q · {ask.question}</p>
        <pre class="whitespace-pre-wrap font-sans text-body {ask.failed ? 'text-danger' : 'text-ask'}">{ask.text}</pre>
        <p class="text-meta text-muted">
          {[!ask.done ? "writing…" : ask.failed ? "failed" : ask.cancelled ? "cancelled" : null,
            ask.ttft_ms != null ? `${ask.ttft_ms} ms to first token` : null].filter(Boolean).join(" · ")}
        </p>
      </div>
    {:else}
      <p class="text-small text-muted">Ask about the call, for example "what did they say the budget was?".</p>
    {/each}
  </div>
</div>
