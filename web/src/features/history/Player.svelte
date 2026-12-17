<script lang="ts">
  // One <audio> element against the core's stereo WAV (left mic, right far).
  // Solo/mute per lane goes through Web Audio on the same element, so the file
  // is never decoded whole; without Web Audio the player still plays.
  import Button from "../../components/ui/Button.svelte";
  import Chip from "../../components/ui/Chip.svelte";
  import { SPEEDS, seekFor, sessionTime, type RecAudio } from "../../lib/review";
  import { clock } from "../../lib/state";

  let { src, audio, total, time = $bindable(0), playing = $bindable(false) }: {
    src: string; audio: RecAudio; total: number; time: number; playing: boolean;
  } = $props();

  let el: HTMLAudioElement;
  let speed = $state(1);
  let heard = $state({ mic: true, far: true });
  let failed = $state(false);
  let gains: { mic: GainNode; far: GainNode } | null = null;
  let context: AudioContext | null = null;
  const canMix = typeof AudioContext !== "undefined";

  function wire() {
    if (!canMix || context) return;
    try {
      context = new AudioContext();
      const source = context.createMediaElementSource(el);
      const split = context.createChannelSplitter(2);
      const merge = context.createChannelMerger(2);
      const mic = context.createGain();
      const far = context.createGain();
      source.connect(split);
      split.connect(mic, 0);
      split.connect(far, 1);
      // Each lane, mono, to both ears.
      for (const g of [mic, far]) { g.connect(merge, 0, 0); g.connect(merge, 0, 1); }
      merge.connect(context.destination);
      gains = { mic, far };
      apply();
    } catch {
      context = null;
      gains = null;
    }
  }

  function apply() {
    if (!gains) return;
    gains.mic.gain.value = heard.mic ? 1 : 0;
    gains.far.gain.value = heard.far ? 1 : 0;
  }

  function toggleLane(lane: "mic" | "far") {
    heard = { ...heard, [lane]: !heard[lane] };
    apply();
  }

  // Seek to a time on the session clock, clamped to the audio.
  export function seek(t: number) {
    el.currentTime = Math.max(0, Math.min(t, audio.t1) - audio.t0);
    time = sessionTime(audio, el.currentTime);
  }
  // Seek to where a line or note is, a second early: a line's start is approximate.
  export function seekLine(t: number) {
    el.currentTime = seekFor(audio, t);
    time = sessionTime(audio, el.currentTime);
  }
  export function toggle() {
    if (el.paused) {
      wire();
      void context?.resume();
      void el.play().catch(() => (failed = true));
    } else el.pause();
  }
  export function nudge(seconds: number) {
    seek(time + seconds);
  }

  $effect(() => { el.playbackRate = speed; el.preservesPitch = true; });
</script>

<div data-testid="player" class="flex flex-wrap items-center gap-2 rounded-card border border-line bg-surface p-2">
  <audio
    bind:this={el} {src} preload="metadata" class="hidden"
    ontimeupdate={() => (time = sessionTime(audio, el.currentTime))}
    onplay={() => (playing = true)} onpause={() => (playing = false)} onended={() => (playing = false)}
    onerror={() => (failed = true)}
  ></audio>
  <Button variant="primary" testid="play" aria-label={playing ? "Pause" : "Play"} onclick={toggle}>{playing ? "❚❚" : "▶"}</Button>
  <span data-testid="player-time" class="min-w-24 text-small tabular-nums">{clock(time)} / {clock(total)}</span>
  <label class="text-small text-muted">
    <span class="sr-only">Speed</span>
    <select
      data-testid="speed" aria-label="Speed" value={speed} onchange={(e) => (speed = Number(e.currentTarget.value))}
      class="min-h-9 rounded-control border border-line-strong bg-raised px-2 text-small text-fg"
    >{#each SPEEDS as s (s)}<option value={s}>{s}×</option>{/each}</select>
  </label>
  {#if canMix}
    <Chip pressed={heard.mic} testid="lane-mic" label="Hear you" onclick={() => toggleLane("mic")}>you {heard.mic ? "◉" : "○"}</Chip>
    <Chip pressed={heard.far} testid="lane-far" label="Hear them" onclick={() => toggleLane("far")}>them {heard.far ? "◉" : "○"}</Chip>
  {/if}
  {#if failed}<p role="alert" class="w-full text-small text-danger" data-testid="player-error">The audio could not be played.</p>{/if}
</div>
