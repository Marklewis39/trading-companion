// Finds the app on this PC and keeps the key it handed out. The key is stored in the browser's own storage for this
// extension; websites cannot read it, and it cannot change settings, read keys or start a trade.
import { setBase, TOKEN_KEY } from "../src/api";
import { chromeApi } from "./chrome";

export const PORTS = [47811, 47812, 47813, 47814, 47815]; // the same list as PORTS in core/app/api/server.py
const KEY = "token";

/** The app answers every request, also refused ones, with JSON in its own form: that is how it is recognised. */
async function answers(port: number): Promise<boolean> {
  try {
    const r = await fetch(`http://127.0.0.1:${port}/v1/health`, { signal: AbortSignal.timeout(1500) });
    const code = ((await r.json()) as { error?: { code?: string } }).error?.code;
    return code === "unauthorized" || code === "bad_origin";
  } catch {
    return false;
  }
}

export async function findApp(): Promise<boolean> {
  const found = PORTS[(await Promise.all(PORTS.map(answers))).indexOf(true)];
  if (found === undefined) return false;
  setBase(`http://127.0.0.1:${found}`);
  return true;
}

export async function loadKey(): Promise<boolean> {
  const saved = (await chromeApi.storage.local.get(KEY))[KEY];
  if (typeof saved !== "string") return false;
  sessionStorage.setItem(TOKEN_KEY, saved);
  return true;
}

export async function saveKey(token: string): Promise<void> {
  await chromeApi.storage.local.set({ [KEY]: token });
  sessionStorage.setItem(TOKEN_KEY, token);
}

export async function forgetKey(): Promise<void> {
  await chromeApi.storage.local.remove(KEY);
  sessionStorage.removeItem(TOKEN_KEY);
}
