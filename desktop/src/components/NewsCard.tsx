// T08 part C/E: which headline sources the app reads, the AI tagging budget and the breaking-news pause.
// Keys are write-only: they go straight to the core's vault and are never shown again.
import { useEffect, useState } from "react";
import { api, ApiError } from "../api";
import type { NewsSettings, NewsStatus } from "../types";
import { ErrorNote } from "./bits";

const SOURCES: { id: keyof NewsSettings; label: string; text: string; keys: { kind: string; label: string }[] }[] = [
  { id: "central_banks", label: "Central banks", text: "Press releases from the Fed, ECB, Bank of England, Bank of Japan, SNB and Bank of Canada. Free, no key.", keys: [] },
  { id: "gdelt", label: "World news (GDELT)", text: "Global headlines, free, no key. Read every 15 minutes.", keys: [] },
  { id: "alpaca", label: "Alpaca News", text: "Stock and crypto headlines. Needs a free Alpaca key id and secret (read-only market data).", keys: [{ kind: "alpaca_key_id", label: "Alpaca key id" }, { kind: "alpaca_secret", label: "Alpaca secret" }] },
  { id: "massive", label: "Massive news", text: "Company news for US stocks. Needs your Massive API key.", keys: [{ kind: "massive_api_key", label: "Massive API key" }] },
  { id: "cryptopanic", label: "CryptoPanic", text: "Crypto headlines. Needs a free CryptoPanic token.", keys: [{ kind: "cryptopanic_token", label: "CryptoPanic token" }] },
];

function KeyField({ kind, label, saved, onSaved }: { kind: string; label: string; saved: boolean; onSaved: () => void }) {
  const [value, setValue] = useState("");
  const [error, setError] = useState<string | null>(null);
  const save = async () => {
    setError(null);
    try {
      await api("/v1/credentials", { method: "POST", body: { kind, label, value: value.trim() } });
      setValue("");
      onSaved();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not save the key");
    }
  };
  return (
    <div className="stack-s">
      <label>
        {label} {saved && <span className="muted small">(saved)</span>}
        <input type="password" autoComplete="off" value={value} placeholder={saved ? "Saved. Paste a new one to replace it." : "Paste it here"} onChange={(e) => setValue(e.target.value)} />
      </label>
      <button className="btn btn-ghost" disabled={!value.trim()} onClick={() => void save()}>
        Save {label.toLowerCase()}
      </button>
      <ErrorNote text={error} />
    </div>
  );
}

export function NewsCard() {
  const [s, setS] = useState<NewsSettings | null>(null);
  const [keys, setKeys] = useState<string[]>([]);
  const [status, setStatus] = useState<NewsStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const load = () => {
    api<{ settings: NewsSettings; keys: string[] }>("/v1/news/settings").then((r) => (setS(r.settings), setKeys(r.keys)), () => setS(null));
    api<{ status: NewsStatus | null }>("/v1/news").then((r) => setStatus(r.status), () => setStatus(null));
  };
  useEffect(load, []);
  if (!s) return null;
  const save = async (next: NewsSettings) => {
    setError(null);
    setSaved(false);
    setS(next);
    try {
      const r = await api<{ settings: NewsSettings; status: NewsStatus }>("/v1/news/settings", { method: "PUT", body: next });
      setS(r.settings);
      setStatus(r.status);
      setSaved(true);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not save");
    }
  };
  const set = <K extends keyof NewsSettings>(k: K, v: NewsSettings[K]) => void save({ ...s, [k]: v });
  return (
    <section className="card stack-s" aria-label="News sources">
      <h2>News sources</h2>
      <p className="muted small">
        Big news pauses new trades on the markets it moves for a few minutes. The economic calendar always comes from your MT5 terminal.
      </p>
      {SOURCES.map((src) => (
        <div key={src.id} className="stack-s">
          <label className="check">
            <input type="checkbox" checked={Boolean(s[src.id])} onChange={(e) => set(src.id, e.target.checked as never)} /> {src.label}
          </label>
          <p className="muted small">{src.text}</p>
          {Boolean(s[src.id]) && src.keys.map((k) => <KeyField key={k.kind} kind={k.kind} label={k.label} saved={keys.includes(k.kind)} onSaved={load} />)}
        </div>
      ))}
      <h3>AI headline sorting</h3>
      <label className="check">
        <input type="checkbox" checked={s.ai_tagging} onChange={(e) => set("ai_tagging", e.target.checked)} /> Use Claude to sort headlines (only the headline text and your market list are sent)
      </label>
      {s.ai_tagging && (
        <>
          <KeyField kind="llm_api_key" label="Anthropic API key" saved={keys.includes("llm_api_key")} onSaved={load} />
          <label>
            Daily AI budget (US$)
            <input type="number" min={0} max={5} step={0.05} value={s.daily_ai_budget_usd} onChange={(e) => set("daily_ai_budget_usd", Number(e.target.value))} />
          </label>
          <p className="muted small">Without a key, or when the budget is used up, headlines are sorted by built-in keyword rules.</p>
        </>
      )}
      <h3>Breaking news</h3>
      <label>
        Pause new trades for (minutes)
        <input type="number" min={15} max={30} value={s.pause_minutes} onChange={(e) => set("pause_minutes", Number(e.target.value))} />
      </label>
      <label className="check">
        <input type="checkbox" checked={s.cut_intraday_risk} onChange={(e) => set("cut_intraday_risk", e.target.checked)} /> Also halve trades opened in the last 24 hours on that market
      </label>
      {status && (
        <div className="muted small">
          Sorting: {status.tagger}
          {status.ai_budget > 0 && ` · AI spent today $${status.ai_spent_today.toFixed(2)} of $${status.ai_budget.toFixed(2)}`}
          {status.sources.filter((x) => x.error).map((x) => (
            <p key={x.name} className="note note-warn small">{x.name}: {x.error}</p>
          ))}
          {status.notes.map((n) => (
            <p key={n} className="note note-warn small">{n}</p>
          ))}
          {status.tagger_note && <p className="small">{status.tagger_note}</p>}
        </div>
      )}
      {saved && <p className="small" role="status">Saved.</p>}
      <ErrorNote text={error} />
    </section>
  );
}
