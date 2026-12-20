// Platforms that are connected over the internet, and manual mode (T06). Drawn from the list the core sends, so a new
// platform needs no new screen. Keys go one way: into Windows' own safe. They are never shown again.
import { KeyRound, PlugZap } from "lucide-react";
import { useState } from "react";
import { api, ApiError } from "../api";
import { money } from "../format";
import { Term } from "../learn";
import type { PlatformInfo, SetupInfo } from "../types";
import { ErrorNote } from "./bits";

type Rule = { key: string; values: string[] } | null;
type TestResult = { ok: boolean; message?: string; label?: string; markets?: number; balance?: string; currency?: string };

export function PlatformSetup({ info, save, reload }: { info: SetupInfo; save: (body: Record<string, unknown>) => Promise<boolean>; reload: () => Promise<unknown> }) {
  const ob = info.onboarding;
  return (
    <>
      {(info.platforms ?? []).map((p) => {
        const on = ob.platform === p.id;
        return (
          <div key={p.id} className="stack-s">
            <label className={`mode ${on ? "mode-on" : ""}`}>
              <input type="radio" name="platform" checked={on} onChange={() => void save({ platform: p.id, mt5_terminal: null, platform_settings: {} })} />
              <span>
                <strong>{p.name}</strong> <span className="muted small">{p.about}</span>
              </span>
            </label>
            {on && <Details p={p} answers={ob.platform_settings ?? {}} save={save} reload={reload} />}
          </div>
        );
      })}
    </>
  );
}

function Details({ p, answers, save, reload }: { p: PlatformInfo; answers: Record<string, string>; save: (body: Record<string, unknown>) => Promise<boolean>; reload: () => Promise<unknown> }) {
  const [typed, setTyped] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<TestResult | null>(null);
  const value = (key: string) => answers[key] ?? p.choices.find((c) => c.key === key)?.options[0]?.value ?? "";
  const shown = (rule: Rule) => rule === null || rule.values.includes(value(rule.key));
  const secrets = p.secrets.filter((s) => shown(s.only_if));

  const run = async (job: () => Promise<void>) => {
    setBusy(true);
    setError(null);
    try {
      await job();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "The core is not reachable");
    }
    setBusy(false);
  };
  const keep = (kind: string, label: string) =>
    run(async () => {
      await api("/v1/credentials", { body: { kind, label: `${p.name}: ${label}`, value: (typed[kind] ?? "").trim() } });
      setTyped((t) => ({ ...t, [kind]: "" }));
      setResult(null);
      await reload();
    });
  const check = () =>
    run(async () => {
      setResult(null);
      const settings = Object.fromEntries(p.choices.map((c) => [c.key, value(c.key)]));
      setResult(await api<TestResult>("/v1/setup/test", { body: { platform: p.id, settings } }));
    });

  return (
    <section className="card stack-s" aria-label={`${p.name} settings`}>
      {p.choices.filter((c) => shown(c.only_if)).map((c) => (
        <label key={c.key}>
          {c.label}
          <select
            value={value(c.key)}
            onChange={(e) => {
              setResult(null);
              void save({ platform: p.id, platform_settings: { ...answers, [c.key]: e.target.value } });
            }}
          >
            {c.options.map((o) => (
              <option key={o.value} value={o.value}>
                {o.label}
              </option>
            ))}
          </select>
        </label>
      ))}
      <ol className="small steps">
        {p.steps.map((s) => (
          <li key={s}>{s}</li>
        ))}
      </ol>
      {secrets.map((s) => (
        <div key={s.kind} className="stack-s">
          <label>
            {s.label} {s.saved && <span className="muted small">saved on this PC, ends in {s.saved.replace("…", "")}</span>}
            <input type="password" autoComplete="off" spellCheck={false} value={typed[s.kind] ?? ""} onChange={(e) => setTyped({ ...typed, [s.kind]: e.target.value })} />
          </label>
          <button className="btn btn-ghost" disabled={busy || (typed[s.kind] ?? "").trim().length < 8} onClick={() => void keep(s.kind, s.label)}>
            <KeyRound size={16} aria-hidden /> Save {s.label}
          </button>
        </div>
      ))}
      {secrets.length > 0 && <p className="small muted">Keys are kept in Windows Credential Manager on this PC and are never shown again.</p>}
      <button className="btn" disabled={busy} onClick={() => void check()}>
        <PlugZap size={16} aria-hidden /> {busy ? "Connecting…" : "Test the connection"}
      </button>
      <ErrorNote text={error} />
      {result && (
        <div role="status" className={`note ${result.ok ? "" : "note-warn"}`}>
          {result.ok ? (
            <>
              It works: {result.label}. <Term k="markets_count">{result.markets}</Term> markets found.
              {result.balance && result.currency !== undefined && (
                <>
                  {" "}
                  Balance <Term k="balance">{money(result.balance, result.currency)}</Term>.
                </>
              )}
            </>
          ) : (
            result.message
          )}
        </div>
      )}
    </section>
  );
}
