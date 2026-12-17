// The console's connection to the core: connect, say so, reconnect.
//
// A console that gives up silently mid-call is bad; one that looks connected
// while it is not is worse, because every control still responds and nothing
// happens. So a closed socket is always reported, and retried: after 1 s, or
// after 5 s when the core refused the token (1008), since only a core
// restarted with that token helps.

import type { AppEvent } from "./protocol";

export const RETRY_MS = 1000;
export const RETRY_REFUSED_MS = 5000;

export interface Link {
  send(message: Record<string, unknown>): void;
  close(): void;
}

export interface LinkOptions {
  token: string;
  onEvent(event: AppEvent): void;
  // Called on every (re)connection, after `connection: true` was reported.
  onOpen?(): void;
  // Injected for tests; defaults to the page's own.
  location?: Pick<Location, "protocol" | "host">;
  WebSocketImpl?: typeof WebSocket;
}

export function socketUrl(loc: Pick<Location, "protocol" | "host">, token: string): string {
  const scheme = loc.protocol === "https:" ? "wss" : "ws";
  return `${scheme}://${loc.host}/console?token=${encodeURIComponent(token)}`;
}

export function connectLink(options: LinkOptions): Link {
  const WS = options.WebSocketImpl ?? WebSocket;
  const loc = options.location ?? window.location;
  let socket: WebSocket | null = null;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let closed = false;

  const open = () => {
    socket = new WS(socketUrl(loc, options.token));
    socket.addEventListener("open", () => {
      options.onEvent({ type: "connection", connected: true });
      options.onOpen?.();
    });
    socket.addEventListener("message", (event) => {
      let parsed: AppEvent;
      try {
        parsed = JSON.parse(String(event.data)) as AppEvent;
      } catch {
        return; // A frame that is not JSON is not ours to interpret.
      }
      try {
        options.onEvent(parsed);
      } catch (error) {
        // A bug in handling one event must not pass for a quiet connection:
        // say which event broke, and keep handling the next ones.
        console.error(`console: could not apply a ${parsed?.type ?? "?"} event`, error);
      }
    });
    socket.addEventListener("close", (event) => {
      const refused = event.code === 1008;
      options.onEvent({ type: "connection", connected: false, refused });
      if (!closed) timer = setTimeout(open, refused ? RETRY_REFUSED_MS : RETRY_MS);
    });
  };
  open();

  return {
    send(message) {
      if (socket?.readyState === WS.OPEN) socket.send(JSON.stringify(message));
    },
    close() {
      closed = true;
      clearTimeout(timer);
      socket?.close();
    },
  };
}
