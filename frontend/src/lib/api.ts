// Talking to the Meitapo core: REST with the session token, plus an event stream.

import type { AppEvent } from "./types";

const TOKEN_KEY = "meitapo-token";

/** The window opens at …/#token=…[&chat=…]; keep the token for reloads, then hide it from the address. */
function readHash(): { token: string; chat: string | null } {
  const params = new URLSearchParams(location.hash.slice(1));
  const fromHash = params.get("token");
  if (fromHash) {
    sessionStorage.setItem(TOKEN_KEY, fromHash);
    history.replaceState(null, "", location.pathname);
  }
  return { token: fromHash ?? sessionStorage.getItem(TOKEN_KEY) ?? "", chat: params.get("chat") };
}

const { token, chat: initialChat } = readHash();

/** A chat to open at start, when the address names one. */
export { initialChat };

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
    // What the core refused, as a stable code the interface has words for (meitapo/errors.py).
    readonly code: string = "",
    readonly params: Record<string, string> = {},
  ) {
    super(message);
  }
}

export async function api<T = unknown>(path: string, init: RequestInit = {}): Promise<T> {
  const response = await fetch(`/api${path}`, {
    ...init,
    headers: { "Content-Type": "application/json", "X-Meitapo-Token": token, ...init.headers },
  });
  if (!response.ok) {
    let detail = response.statusText;
    let code = "";
    let params: Record<string, string> = {};
    try {
      const body = await response.json();
      detail = typeof body.detail === "string" ? body.detail : detail;
      code = typeof body.code === "string" ? body.code : "";
      params = body.params && typeof body.params === "object" ? body.params : {};
    } catch {
      /* not JSON */
    }
    throw new ApiError(detail, response.status, code, params);
  }
  return (await response.json()) as T;
}

export const post = <T = unknown>(path: string, body?: unknown) =>
  api<T>(path, { method: "POST", body: body === undefined ? undefined : JSON.stringify(body) });

/** Stream core events; reconnects with backoff. `onOpen` runs on every (re)connection. */
export function connectEvents(onEvent: (event: AppEvent) => void, onOpen: () => void, onClose: () => void): () => void {
  let socket: WebSocket | null = null;
  let delay = 300;
  let stopped = false;

  const open = () => {
    socket = new WebSocket(`ws://${location.host}/api/events?token=${encodeURIComponent(token)}`);
    socket.onopen = () => {
      delay = 300;
      onOpen();
    };
    socket.onmessage = (message) => onEvent(JSON.parse(message.data) as AppEvent);
    socket.onclose = () => {
      onClose();
      if (!stopped) {
        setTimeout(open, delay);
        delay = Math.min(delay * 2, 5000);
      }
    };
  };
  open();
  return () => {
    stopped = true;
    socket?.close();
  };
}
