// Talks to the Python sidecar: REST for reading and acting, one WebSocket for pushed changes.
// The shell hands the window a loopback port and a token (preload.cjs); nothing else is reachable.

export interface Endpoint {
  port: number;
  token: string;
}

declare global {
  interface Window {
    openhood?: {
      endpoint: () => Promise<Endpoint>;
      pickFolder: (title: string) => Promise<string | null>;
      /** Shows a folder in the system's file manager; false when it could not. */
      openFolder?: (path: string) => Promise<boolean>;
      /** Gives the shell the theme's colours for the window controls drawn over the title bar. */
      titleBar?: (colours: { color: string; symbolColor: string }) => Promise<void>;
    };
  }
}

export type Push =
  | { type: "session"; id: string; data: unknown }
  | { type: "sidebar" | "home" | "project" | "theme" | "connections" }
  | { type: "compare"; id: string }
  | { type: "crew"; id: string; data: unknown }
  | { type: "crew_setup" }
  | { type: "closed"; id: string };

let endpoint: Endpoint | null = null;

/** The shell's endpoint. In a plain browser (tests, design checks) `?port=&token=` stands in. */
export async function connect(): Promise<Endpoint> {
  if (endpoint) return endpoint;
  if (window.openhood) {
    endpoint = await window.openhood.endpoint();
  } else {
    const query = new URLSearchParams(window.location.search);
    endpoint = { port: Number(query.get("port")), token: query.get("token") ?? "" };
  }
  return endpoint;
}

function address(path: string, params: Record<string, string | undefined> = {}): string {
  const { port, token } = endpoint ?? { port: 0, token: "" };
  const query = new URLSearchParams({ token });
  for (const [key, value] of Object.entries(params)) if (value !== undefined) query.set(key, value);
  return `http://127.0.0.1:${port}${path}?${query.toString()}`;
}

async function request<T>(method: string, path: string, body?: unknown, params?: Record<string, string | undefined>): Promise<T> {
  const reply = await fetch(address(path, params), {
    method,
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!reply.ok) throw new Error(`${method} ${path}: ${reply.status}`);
  return (await reply.json()) as T;
}

export const get = <T,>(path: string, params?: Record<string, string | undefined>) => request<T>("GET", path, undefined, params);
export const post = <T,>(path: string, body: unknown = {}, params?: Record<string, string | undefined>) =>
  request<T>("POST", path, body, params);
export const del = <T,>(path: string) => request<T>("DELETE", path);

/** The palette: a style sheet of CSS variables made by themes.py. `bust` reloads it. */
export function themeUrl(bust: number): string {
  return address("/theme.css", { v: String(bust) });
}

/** Listens for pushed changes; reconnects by itself. Returns the function that stops it. */
export function listen(onPush: (push: Push) => void, onLink: (open: boolean) => void): () => void {
  let socket: WebSocket | null = null;
  let stopped = false;
  let retry: number | undefined;
  const open = () => {
    const { port, token } = endpoint ?? { port: 0, token: "" };
    socket = new WebSocket(`ws://127.0.0.1:${port}/api/events?token=${token}`);
    socket.onopen = () => onLink(true);
    socket.onmessage = (message: MessageEvent<string>) => onPush(JSON.parse(message.data) as Push);
    socket.onclose = () => {
      onLink(false);
      if (!stopped) retry = window.setTimeout(open, 1000);
    };
  };
  open();
  return () => {
    stopped = true;
    window.clearTimeout(retry);
    socket?.close();
  };
}
