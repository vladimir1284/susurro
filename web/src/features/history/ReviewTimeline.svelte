<script lang="ts">
  // The whole session on one bar: who spoke when, notes, questions, hints, the
  // part that has audio, and the playhead. Drawn from the transcript's times,
  // not from the audio, so it needs no decoding and works with no audio.
  import { activity, valueText, type Recording } from "../../lib/review";

  let { rec, total, time, marks = [], onseek }: {
    rec: Recording; total: number; time: number; marks?: number[]; onseek: (t: number) => void;
  } = $props();

  const far = $derived(activity(rec, "far"));
  const mic = $derived(activity(rec, "mic"));
  const pct = (t: number) => `${Math.max(0, Math.min(100, (t / Math.max(total, 1)) * 100))}%`;
  let bar: HTMLDivElement;

  function at(event: PointerEvent): number {
    const box = bar.getBoundingClientRect();
    return Math.max(0, Math.min(total, ((event.clientX - box.left) / box.width) * total));
  }
  function down(event: PointerEvent) {
    bar.setPointerCapture(event.pointerId);
    onseek(at(event));
  }
  function move(event: PointerEvent) {
    if (bar.hasPointerCapture(event.pointerId)) onseek(at(event));
  }
  function key(event: KeyboardEvent) {
    const step = { ArrowLeft: -5, ArrowRight: 5, PageDown: -60, PageUp: 60 }[event.key];
    if (event.key === "Home") onseek(0);
    else if (event.key === "End") onseek(total);
    else if (step === undefined) return;
    else onseek(Math.max(0, Math.min(total, time + step)));
    event.preventDefault();
  }
  const hatch = "background-image: repeating-linear-gradient(45deg, var(--color-line) 0 4px, transparent 4px 8px)";
</script>

<div
  bind:this={bar} role="slider" tabindex="0" data-testid="timeline" aria-label="Position in the session"
  aria-valuemin={0} aria-valuemax={Math.round(total)} aria-valuenow={Math.round(time)} aria-valuetext={valueText(time, total)}
  onpointerdown={down} onpointermove={move} onkeydown={key}
  class="relative h-12 w-full cursor-pointer touch-none select-none overflow-hidden rounded-control border border-line bg-surface-2"
>
  {#if rec.audio}
    <!-- Outside the recorded audio: hatched, "no audio here". -->
    {#if rec.audio.t0 > 0}<div class="absolute inset-y-0 left-0" data-testid="no-audio" style="width:{pct(rec.audio.t0)};{hatch}"></div>{/if}
    {#if rec.audio.t1 < total}<div class="absolute inset-y-0 right-0" style="left:{pct(rec.audio.t1)};{hatch}"></div>{/if}
  {:else}
    <div class="absolute inset-0" data-testid="no-audio" style={hatch}></div>
  {/if}
  {#each far as s, i (i)}<div class="absolute top-2 h-3 rounded-sm bg-them" style="left:{pct(s.start)};width:max({pct(s.end - s.start)},2px)"></div>{/each}
  {#each mic as s, i (i)}<div class="absolute top-7 h-3 rounded-sm bg-you" style="left:{pct(s.start)};width:max({pct(s.end - s.start)},2px)"></div>{/each}
  {#each rec.user_notes as n (n.note_id)}<div class="absolute bottom-0 h-2 w-0.5 bg-note" data-testid="mark-note" style="left:{pct(n.t)}"></div>{/each}
  {#each rec.questions as q (q.ask_id)}<div class="absolute bottom-0 h-2 w-0.5 bg-ask" style="left:{pct(q.at)}"></div>{/each}
  {#each marks as t, i (i)}<div class="absolute inset-y-0 w-0.5 bg-hint" data-testid="mark-hit" style="left:{pct(t)}"></div>{/each}
  <div class="absolute inset-y-0 w-0.5 bg-fg" data-testid="playhead" style="left:{pct(time)}"></div>
</div>
