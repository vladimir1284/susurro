// Keep the screen on during a call, where the browser allows it.
//
// `navigator.wakeLock` exists only in a secure context: over `http://<LAN IP>`
// it is absent. That is not an error; `supported()` tells the UI so it can say
// that the phone may lock the screen.

type Sentinel = { release(): Promise<void>; released: boolean };
type WakeLockNav = { wakeLock?: { request(type: "screen"): Promise<Sentinel> } };

export function supported(nav: object = navigator): boolean {
  return Boolean((nav as WakeLockNav).wakeLock);
}

// Holds the lock while `hold(true)`; asks again when the page becomes visible
// (the browser drops it when the tab is hidden). Never throws.
export function createWakeLock(nav: object = navigator, doc: Document = document) {
  let wanted = false;
  let sentinel: Sentinel | null = null;
  // A request in flight. Without it, hold(true) and a visibility change both
  // ask, and the first lock granted is orphaned: nothing would release it.
  let pending: Promise<void> | null = null;

  const acquire = async () => {
    const api = (nav as WakeLockNav).wakeLock;
    if (!api || !wanted || pending || (sentinel && !sentinel.released)) return;
    pending = (async () => {
      try {
        const granted = await api.request("screen");
        // hold(false) may have come while the request was in flight.
        if (wanted) sentinel = granted;
        else void granted.release().catch(() => {});
      } catch {
        sentinel = null; // denied (low battery, hidden page): try again on the next visibility change
      } finally {
        pending = null;
      }
    })();
    await pending;
  };
  const onVisible = () => {
    if (doc.visibilityState === "visible") void acquire();
  };
  doc.addEventListener("visibilitychange", onVisible);

  return {
    hold(on: boolean) {
      wanted = on;
      if (on) void acquire();
      else {
        const current = sentinel;
        sentinel = null;
        void current?.release().catch(() => {});
      }
    },
    dispose() {
      doc.removeEventListener("visibilitychange", onVisible);
      this.hold(false);
    },
  };
}
