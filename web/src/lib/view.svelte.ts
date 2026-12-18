// The screen shown, kept in the URL hash. No router library: the hash is the
// state, so Android's back button closes a screen instead of leaving the page,
// and the `?token=` query is never touched.
//
//   #/            home          #/profiles            list
//   #/live        live          #/profiles/<id>       editor
//   #/audio       audio         #/profiles/new[/<id>] editor, new (copy of <id>)
//   #/history     sessions      #/history/<id>        review of one session
//   #/models      models

export type Route = "/" | "/live" | "/audio" | "/profiles" | "/history" | "/models";
const ROUTES: readonly Route[] = ["/", "/live", "/audio", "/profiles", "/history", "/models"];

export interface Location {
  route: Route;
  // Path segments after the route: the profile id, "new", the id copied from.
  args: string[];
}

export function parseHash(hash: string): Location {
  const path = hash.replace(/^#/, "") || "/";
  const [head, ...rest] = path.split("/").filter(Boolean);
  const route = `/${head ?? ""}` as Route;
  if (!(ROUTES as readonly string[]).includes(route)) return { route: "/", args: [] };
  // Only these routes take arguments.
  return { route, args: route === "/profiles" || route === "/history" ? rest.map(decodeURIComponent) : [] };
}

export function hashOf(route: Route, args: string[] = []): string {
  const tail = args.map(encodeURIComponent).join("/");
  const path = route === "/" ? "" : route + (tail ? `/${tail}` : "");
  return path;
}

// A screen that must be asked before it is left (unsaved changes).
export interface Guard {
  dirty(): boolean;
  // Called when a move away was blocked; `proceed()` completes it.
  blocked(proceed: () => void): void;
}

class View {
  private current = parseHash(typeof location === "undefined" ? "" : location.hash);
  route = $state<Route>(this.current.route);
  args = $state<string[]>(this.current.args);
  guard: Guard | null = null;

  constructor() {
    if (typeof window !== "undefined") {
      window.addEventListener("hashchange", () => this.onHash());
      window.addEventListener("beforeunload", (event) => {
        if (this.guard?.dirty()) event.preventDefault();
      });
    }
  }

  private apply(next: Location): void {
    this.current = next;
    this.route = next.route;
    this.args = next.args;
  }

  private onHash(): void {
    const next = parseHash(location.hash);
    if (this.guard?.dirty() && (next.route !== this.current.route || next.args.join("/") !== this.current.args.join("/"))) {
      // Put the hash back (the browser's back button already moved it) and ask.
      const back = hashOf(this.current.route, this.current.args);
      history.replaceState(history.state, "", back ? `#${back}` : location.pathname + location.search);
      this.guard.blocked(() => this.force(next.route, next.args));
      return;
    }
    this.apply(next);
  }

  go(route: Route, args: string[] = []): void {
    const next: Location = { route, args };
    if (next.route === this.current.route && next.args.join("/") === this.current.args.join("/")) return;
    if (this.guard?.dirty()) {
      this.guard.blocked(() => this.force(route, args));
      return;
    }
    this.force(route, args);
  }

  // Rewrite the address bar without changing the screen: a profile that was
  // new and has just been saved is now at its own address.
  replaceUrl(route: Route, args: string[] = []): void {
    const hash = hashOf(route, args);
    history.replaceState(history.state, "", hash ? `#${hash}` : location.pathname + location.search);
  }

  // Move without asking.
  force(route: Route, args: string[] = []): void {
    const hash = hashOf(route, args);
    location.hash = hash;
    this.apply({ route, args });
  }
}

export const view = new View();
