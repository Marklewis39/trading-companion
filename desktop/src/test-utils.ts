import { configure } from "@testing-library/react";
// Shared test helpers: a fetch stub with routes, and the T30/T22 check that every number has a glossary term.
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { vi } from "vitest";

configure({ asyncUtilTimeout: 10_000 }); // a busy machine must not fail the tests

export const GLOSSARY_KEYS = new Set(
  [...readFileSync(resolve(__dirname, "../../core/content/glossary.yaml"), "utf-8").matchAll(/^([a-z_]+):\s*$/gm)].map((m) => m[1]),
);

export function mockFetch(routes: Record<string, unknown>) {
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    const key = Object.keys(routes).sort((a, b) => b.length - a.length).find((k) => url.startsWith(k));
    if (!key) return new Response(JSON.stringify({ error: { code: "not_found", message: "no" } }), { status: 404 });
    const r = routes[key];
    const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    const out = typeof r === "function" ? (r as (b: unknown) => unknown)(body) : r;
    // a route may answer with an error: { __status: 409, error: { code, message } }
    const status = (out as { __status?: number } | null)?.__status ?? 200;
    return new Response(JSON.stringify(out), { status });
  }));
}

export const NUMERIC = /^[(\s]*[→+−-]?\s*[$€£]?\s*\d[\d.,\s]*(%|lots|USD)?[)\s]*$/;

/** Every element with class "num" and every bare number shown must sit inside a [data-term] with a glossary key. */
export function uncovered(root: HTMLElement): string[] {
  const bad: string[] = [];
  const check = (el: Element | null, what: string) => {
    const t = el?.closest("[data-term]");
    if (!t) bad.push(`no term: ${what}`);
    else if (!GLOSSARY_KEYS.has(t.getAttribute("data-term") ?? "")) bad.push(`unknown term ${t.getAttribute("data-term")}: ${what}`);
  };
  root.querySelectorAll(".num").forEach((el) => check(el, el.textContent ?? ""));
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  let n = walker.nextNode();
  let count = 0;
  while (n) {
    const txt = n.textContent ?? "";
    const parent = n.parentElement;
    if (NUMERIC.test(txt) && txt.trim() && parent && !parent.closest("option, select, input, label, legend")) {
      count++;
      check(parent, txt.trim());
    }
    n = walker.nextNode();
  }
  if (count === 0) bad.push("no numbers found: the fixture did not render");
  return bad;
}

