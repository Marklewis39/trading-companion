// Talks to the local core API. The token never goes in a URL that reaches a server: in dev it arrives in the
// page's #fragment (never sent over the network) and is kept in sessionStorage; in the Tauri app it comes from
// the sidecar handshake.

export const TOKEN_KEY = "tc.token";

export function takeToken(): string | null {
  const m = window.location.hash.match(/token=([A-Za-z0-9_-]+)/);
  if (m) {
    sessionStorage.setItem(TOKEN_KEY, m[1]);
    history.replaceState(null, "", window.location.pathname + window.location.search); // remove it from the address bar (keep ?view=)
  }
  return sessionStorage.getItem(TOKEN_KEY);
}

export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string,
    message: string,
  ) {
    super(message);
  }
}

let base = "";
export function setBase(url: string): void {
  base = url;
}

export async function api<T>(path: string, init: { method?: string; body?: unknown } = {}): Promise<T> {
  const token = sessionStorage.getItem(TOKEN_KEY);
  const res = await fetch(base + path, {
    method: init.method ?? (init.body === undefined ? "GET" : "POST"),
    headers: {
      Authorization: `Bearer ${token ?? ""}`,
      ...(init.body === undefined ? {} : { "Content-Type": "application/json" }),
    },
    body: init.body === undefined ? undefined : JSON.stringify(init.body),
  });
  const data = await res.json().catch(() => null);
  if (!res.ok) {
    const err = data?.error ?? {};
    throw new ApiError(res.status, err.code ?? "error", err.message ?? `Request failed (${res.status})`);
  }
  return data as T;
}

export type StreamMsg = { kind: string; data: Record<string, unknown> };

/** Live events. Reconnects with back-off; the token is sent as the first message, not in the URL. */
export function openStream(onMsg: (m: StreamMsg) => void, onState: (up: boolean) => void): () => void {
  let ws: WebSocket | null = null;
  let stopped = false;
  let delay = 1000;
  const connect = () => {
    const url = (base || window.location.origin).replace(/^http/, "ws") + "/v1/stream";
    ws = new WebSocket(url);
    ws.onopen = () => ws?.send(JSON.stringify({ token: sessionStorage.getItem(TOKEN_KEY) }));
    ws.onmessage = (e) => {
      const m = JSON.parse(e.data) as StreamMsg;
      if (m.kind === "hello") {
        delay = 1000;
        onState(true);
      }
      onMsg(m);
    };
    ws.onclose = () => {
      onState(false);
      if (!stopped) setTimeout(connect, (delay = Math.min(delay * 2, 15000)));
    };
  };
  connect();
  return () => {
    stopped = true;
    ws?.close();
  };
}
