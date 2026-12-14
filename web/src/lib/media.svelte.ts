// Reactive media queries.
class Media {
  // `sm` and up (640 px): the two-column live layout.
  wide = $state(typeof matchMedia === "undefined" ? false : matchMedia("(min-width: 640px)").matches);
  constructor() {
    if (typeof matchMedia === "undefined") return;
    matchMedia("(min-width: 640px)").addEventListener("change", (e) => (this.wide = e.matches));
  }
}
export const media = new Media();

export function prefersReducedMotion(): boolean {
  return typeof matchMedia !== "undefined" && matchMedia("(prefers-reduced-motion: reduce)").matches;
}
