// The Tauri window shell (T29). In a normal browser (dev) every function here is a harmless no-op, so the same
// UI runs in both.

import { setBase } from "./api";

export const inShell = typeof window !== "undefined" && "__TAURI_INTERNALS__" in window;

type CoreInfo = { port: number; token: string };

async function core(): Promise<typeof import("@tauri-apps/api/core")> {
  return import("@tauri-apps/api/core");
}

/** Waits for the core the window started, then points the API client at it. Resolves false on failure. */
export async function connectShell(onError: (msg: string) => void): Promise<boolean> {
  if (!inShell) return false;
  const { invoke } = await core();
  const { listen } = await import("@tauri-apps/api/event");
  const use = (info: CoreInfo) => {
    sessionStorage.setItem("tc.token", info.token); // memory of this window only; never written to disk
    setBase(`http://127.0.0.1:${info.port}`);
  };
  return new Promise<boolean>((resolve) => {
    let done = false;
    const finish = (ok: boolean) => !done && ((done = true), resolve(ok));
    void listen<CoreInfo>("core-ready", (e) => {
      const restarted = done && sessionStorage.getItem("tc.token") !== e.payload.token;
      use(e.payload);
      if (restarted) window.location.reload(); // the core was started again: load the page afresh with its new port
      else finish(true);
    });
    void listen<string>("core-error", (e) => (onError(e.payload), finish(false)));
    invoke<CoreInfo | null>("core_info").then(
      (info) => info && (use(info), finish(true)),
      (e: unknown) => (onError(String(e)), finish(false)),
    );
  });
}

export type Side = "left" | "right" | "float";

export async function setMiniWindow(on: boolean): Promise<void> {
  if (inShell) await (await core()).invoke("set_mini", { on });
}

export async function dock(side: Side): Promise<void> {
  if (inShell) await (await core()).invoke("dock", { side });
}

export async function setOnTop(on: boolean): Promise<void> {
  if (inShell) await (await core()).invoke("set_on_top", { on });
}

export async function windowState(): Promise<{ side: Side; mini: boolean } | null> {
  return inShell ? (await core()).invoke("window_state") : null;
}

/** Start the trading core again (after the price source changed); the page reloads to pick up its new port. */
export async function restartCore(): Promise<void> {
  if (!inShell) return; // dev in a browser: restart the core by hand
  await (await core()).invoke("restart_core");
  window.location.reload();
}

export async function hideWindow(): Promise<void> {
  if (!inShell) return;
  const { getCurrentWindow } = await import("@tauri-apps/api/window");
  await getCurrentWindow().hide();
}

/** A Windows notification, only when the panel is not in front (otherwise the in-panel toast is enough). */
export async function notify(title: string, body: string): Promise<void> {
  if (!inShell || document.hasFocus()) return;
  const n = await import("@tauri-apps/plugin-notification");
  let ok = await n.isPermissionGranted();
  if (!ok) ok = (await n.requestPermission()) === "granted";
  if (ok) n.sendNotification({ title, body });
}

/** Whole-window see-through level, 0.6–1 (the window itself is transparent). */
export function applyOpacity(v: number): void {
  document.documentElement.style.opacity = String(Math.min(1, Math.max(0.6, v)));
}

/** T22: true in the full dashboard window (Tauri label "dashboard", or `?view=dashboard` in a browser). */
export async function isDashboardWindow(): Promise<boolean> {
  if (!inShell) return new URLSearchParams(window.location.search).get("view") === "dashboard";
  const { getCurrentWindow } = await import("@tauri-apps/api/window");
  return getCurrentWindow().label === "dashboard";
}

/** T22: open the full dashboard (a second window in the app; the same tab in a browser, which keeps the token). */
export async function openDashboard(): Promise<void> {
  if (inShell) return (await core()).invoke("open_dashboard");
  window.location.search = "?view=dashboard";
}
