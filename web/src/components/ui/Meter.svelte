<script lang="ts">
  // Level bar. Range -60..0 dBFS, target mark at -12 (spec 03). Colour is never the only signal:
  // role="meter" carries the dBFS value and `fault` shows text via the parent.
  type Zone = "quiet" | "ok" | "clip";
  let { db = -60, zone = "quiet", fault = false, label = "level" }: {
    db?: number; zone?: Zone; fault?: boolean; label?: string;
  } = $props();
  const FLOOR = -60;
  const TARGET = -12;
  const pct = $derived(Math.max(0, Math.min(100, ((db - FLOOR) / -FLOOR) * 100)));
  const target = ((TARGET - FLOOR) / -FLOOR) * 100;
  const fill = { quiet: "bg-muted", ok: "bg-them", clip: "bg-danger" };
</script>

<div
  role="meter" aria-label={label} aria-valuemin={FLOOR} aria-valuemax={0} aria-valuenow={Math.round(db)}
  class="relative h-2 w-full overflow-hidden rounded-pill border border-line bg-surface-2 {fault ? 'border-danger' : ''}"
>
  <div class="h-full transition-[width] duration-90 ease-linear {fill[zone]}" style="width:{pct}%"></div>
  <div class="absolute inset-y-0 w-px bg-hint" style="left:{target}%"></div>
</div>
