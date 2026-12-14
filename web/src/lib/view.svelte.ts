// The screen shown, kept in the URL hash. No router library: the hash is the
// state, so Android's back button closes a screen instead of leaving the page,
// and the `?token=` query is never touched.

export type Route = "/" | "/live" | "/audio";
const ROUTES: readonly Route[] = ["/", "/live", "/audio"];

export function parseHash(hash: string): Route {
  const path = hash.replace(/^#/, "") || "/";
  return (ROUTES as readonly string[]).includes(path) ? (path as Route) : "/";
}

class View {
  route = $state<Route>(parseHash(typeof location === "undefined" ? "" : location.hash));

  constructor() {
    if (typeof window !== "undefined") {
      window.addEventListener("hashchange", () => (this.route = parseHash(location.hash)));
    }
  }

  go(route: Route): void {
    if (parseHash(location.hash) === route) return;
    location.hash = route === "/" ? "" : route;
    this.route = route;
  }
}

export const view = new View();
