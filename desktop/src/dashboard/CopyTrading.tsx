// T18: check a trader before copying anyone. Import their history, then read the verdict, the reasons and the danger
// checks. Following a trader with paper money is in Copier.tsx (T19).
import { FileUp, Monitor, ShieldAlert, ShieldCheck, ShieldQuestion, Trash2 } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { api, ApiError } from "../api";
import { Empty } from "../components/bits";
import { money, pct } from "../format";
import { Term } from "../learn";
import type { DangerCheck, TraderCard, TraderRow } from "../types";
import { Copier } from "./Copier";
import { Stat } from "./parts";

const VERDICT = {
  Copy: { cls: "good", icon: ShieldCheck, text: "Passes every check" },
  Watch: { cls: "mixed", icon: ShieldQuestion, text: "Not proven yet" },
  Avoid: { cls: "bad", icon: ShieldAlert, text: "Too dangerous" },
} as const;
const LEVEL: Record<DangerCheck["level"], string> = { red: "Danger", amber: "Caution", green: "Clear", unknown: "Not checked" };
const MAX_FILE = 20_000_000;
const signed = (v: number, d = 1) => `${v > 0 ? "+" : ""}${pct(v, d)}`;

async function base64(file: File): Promise<string> {
  const bytes = new Uint8Array(await file.arrayBuffer());
  let s = "";
  for (let i = 0; i < bytes.length; i += 0x8000) s += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return btoa(s);
}

export function CopyTrading() {
  const [rows, setRows] = useState<TraderRow[] | null>(null);
  const [card, setCard] = useState<TraderCard | null>(null);
  const [error, setError] = useState("");
  const load = useCallback(() => {
    api<TraderRow[]>("/v1/copy/traders").then(setRows, () => setRows([]));
  }, []);
  useEffect(load, [load]);
  const open = (id: string) =>
    api<TraderCard>(`/v1/copy/traders/${id}`).then((c) => (setCard(c), setError("")), (e) => setError(e instanceof ApiError ? e.message : "Could not open this trader"));
  const forget = async (id: string) => {
    try {
      await api(`/v1/copy/traders/${id}`, { method: "DELETE" });
      setCard(null);
      load();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not remove this trader");
    }
  };
  return (
    <div className="stack">
      <AddTrader onAdded={(c) => (setCard(c), setError(""), load())} />
      {error && <p className="loss small" role="alert">{error}</p>}
      {rows !== null && rows.length === 0 && !card && (
        <Empty>No traders checked yet. Ask a trader for their MetaTrader report or Myfxbook export and import it above.</Empty>
      )}
      {rows !== null && rows.length > 0 && (
        <div className="card">
          <h2>Traders you checked</h2>
          <table className="table">
            <thead>
              <tr><th>Trader</th><th>Verdict</th><th>Score</th><th>Return</th><th>Worst fall</th><th>Trades</th></tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.id} className={card?.id === r.id ? "on" : ""} onClick={() => void open(r.id)} tabIndex={0}
                  onKeyDown={(e) => e.key === "Enter" && void open(r.id)}>
                  <td>{r.name}</td>
                  <td><Verdict v={r.verdict} /></td>
                  <td><Term k="trader_score" className="num">{r.score}</Term></td>
                  <td><Term k="total_return" className={`num ${r.total_return < 0 ? "loss" : "gain"}`}>{signed(r.total_return)}</Term></td>
                  <td><Term k="drawdown" className="num">{pct(r.max_drawdown, 1)}</Term></td>
                  <td><Term k="track_record" className="num">{r.trades}</Term></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {card && <Card c={card} onForget={() => void forget(card.id)} />}
      <Copier />
    </div>
  );
}

function Verdict({ v }: { v: TraderRow["verdict"] }) {
  const x = VERDICT[v], Icon = x.icon;
  return <span className={`badge verdict-${x.cls}`}><Icon size={14} aria-hidden /> {v}</span>;
}

function AddTrader({ onAdded }: { onAdded: (c: TraderCard) => void }) {
  const [name, setName] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [start, setStart] = useState("");
  const [seen, setSeen] = useState("1");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const send = async (path: string, extra: Record<string, string>) => {
    setBusy(true);
    setError("");
    try {
      const body = { name: name.trim() || file?.name.replace(/\.[a-z]+$/i, "").slice(0, 60) || "Open MT5 account", screened: Math.max(1, Math.floor(Number(seen)) || 1),
        ...(Number(start) > 0 ? { start_balance: Number(start) } : {}), ...extra };
      onAdded(await api<TraderCard>(path, { method: "POST", body }));
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "The history could not be checked");
    } finally {
      setBusy(false);
    }
  };
  const fromFile = async () => {
    if (!file) return;
    if (file.size > MAX_FILE) return setError("The file is too large (20 MB at most)");
    await send("/v1/copy/traders:import", { content: await base64(file) });
  };
  return (
    <div className="card stack-s">
      <h2>Check a trader</h2>
      <p className="muted small">
        Import a history the trader shared: an MT4 or MT5 report saved as HTML, a Myfxbook export, or a CSV of closed trades. It stays on this
        computer. Reports are better than CSV files, which leave out trades still open. Checking never copies anything.
      </p>
      <div className="goal-form">
        <label>Name for this trader<input value={name} maxLength={60} onChange={(e) => setName(e.target.value)} /></label>
        <label>History file<input type="file" accept=".htm,.html,.csv,.txt" onChange={(e) => setFile(e.target.files?.[0] ?? null)} /></label>
        <label>Starting balance (only if the file lacks it)<input inputMode="decimal" value={start} onChange={(e) => setStart(e.target.value)} /></label>
        <label>Traders you looked at before choosing<input inputMode="numeric" value={seen} onChange={(e) => setSeen(e.target.value)} /></label>
      </div>
      <div className="copy-row">
        <button className="btn btn-primary" disabled={busy || !file} onClick={() => void fromFile()}>
          <FileUp size={16} aria-hidden /> {busy ? "Checking…" : "Check this history"}
        </button>
        <button className="btn btn-ghost" disabled={busy} onClick={() => void send("/v1/copy/traders:from-account", {})}>
          <Monitor size={16} aria-hidden /> Check the account open in MT5
        </button>
      </div>
      <p className="muted small">
        To check someone's live MT5 account, log MetaTrader in yourself with the investor (read-only) password they gave you. Never type it here.
      </p>
      {error && <p className="loss small" role="alert">{error}</p>}
    </div>
  );
}

export function Card({ c, onForget }: { c: TraderCard; onForget: () => void }) {
  const m = c.metrics, v = VERDICT[c.verdict];
  const [sure, setSure] = useState(false);
  return (
    <section className="card stack-s" aria-label={`Report on ${c.name}`}>
      <div className="copy-row">
        <h2>{c.name}</h2>
        <Verdict v={c.verdict} />
        <span className="spacer" />
        {sure ? (
          <>
            <span className="small">Delete this saved report?</span>
            <button className="btn btn-ghost" onClick={onForget}>Delete</button>
            <button className="btn btn-ghost" onClick={() => setSure(false)}>Keep</button>
          </>
        ) : (
          <button className="icon-btn" aria-label={`Remove ${c.name}`} onClick={() => setSure(true)}><Trash2 size={16} /></button>
        )}
      </div>
      <p className={`verdict-line ${v.cls}`}>{v.text}</p>
      <ul className="reasons">{c.reasons.map((r) => <li key={r}>{r}</li>)}</ul>
      <p className="warn-card small"><strong>How much could follow:</strong> {c.copy.share > 0 && <Term k="copy_share" className="num">{pct(c.copy.share)}</Term>} {c.copy.text}</p>
      <div className="copy-stats">
        <Stat label="Score" term="trader_score">{c.score}</Stat>
        <Stat label="Return" term="total_return" sub="deposits left out">{signed(m.total_return)}</Stat>
        <Stat label="Worst fall" term="drawdown" sub="open trades included">{pct(m.max_drawdown, 1)}</Stat>
        <Stat label="Odds of real skill" term="skill_odds">{pct(m.dsr)}</Stat>
        <Stat label="History" term="track_record" sub={`${m.trades} closed, ${m.open_trades} open`}>{m.months.toFixed(0)} months</Stat>
        <Stat label="Win rate" term="win_rate">{pct(m.win_rate)}</Stat>
        <Stat label="Profit factor" term="profit_factor">{m.profit_factor === null ? "no losses" : m.profit_factor.toFixed(2)}</Stat>
        <Stat label="Sharpe" term="sharpe">{m.sharpe === null ? "–" : m.sharpe.toFixed(2)}</Stat>
        <Stat label="Highest leverage" term="leverage">{m.max_leverage.toFixed(1)}:1</Stat>
        <Stat label="Net profit" term="net_result">{money(m.net_profit, c.currency || "USD", true)}</Stat>
      </div>
      <h3>Growth of 100, with and without open trades</h3>
      <GrowthChart c={c} />
      <p className="muted small">Solid line: open trades included. Dashed line: closed trades only. A wide gap means losses are being held open.</p>
      <h3>Danger checks</h3>
      <ul className="checks">
        {c.detectors.map((d) => (
          <li key={d.key}>
            <span className={`badge level-${d.level}`}>{LEVEL[d.level]}</span>
            <span>
              <strong>{d.name}</strong> {d.measured && <Term k="danger_score" className="num">{Math.round(d.score * 100)}</Term>}
              <br />
              <span className="small">{d.text}</span>
              {d.evidence.length > 0 && d.level !== "green" && <span className="muted small">{` Trade numbers: ${d.evidence.join(", ")}.`}</span>}
            </span>
          </li>
        ))}
      </ul>
      <h3>Requirements</h3>
      <ul className="reasons">{c.gates.map((g) => <li key={g.key}>{g.ok ? "Met" : "Not met"}: {g.label}</li>)}</ul>
      <h3>Month by month</h3>
      <Months returns={m.monthly_returns} />
      {c.notes.map((n) => <p key={n} className="muted small">{n}</p>)}
      <p className="muted small">{c.disclaimer}</p>
    </section>
  );
}

function GrowthChart({ c }: { c: TraderCard }) {
  const { dates, equity, balance } = c.chart;
  if (dates.length < 2) return null;
  const W = 640, H = 160, all = [...equity, ...balance];
  const lo = Math.min(...all), hi = Math.max(...all);
  const pts = (a: number[]) => a.map((y, i) => `${((i / (a.length - 1)) * W).toFixed(1)},${(H - ((y - lo) / (hi - lo || 1)) * H).toFixed(1)}`).join(" ");
  const label = `From ${dates[0]} to ${dates[dates.length - 1]}, 100 grew to ${equity[equity.length - 1].toFixed(0)} with open trades and ${balance[balance.length - 1].toFixed(0)} without`;
  return (
    <svg viewBox={`0 0 ${W} ${H}`} className="growth" role="img" aria-label={label} preserveAspectRatio="none">
      <line x1={0} x2={W} y1={H - ((100 - lo) / (hi - lo || 1)) * H} y2={H - ((100 - lo) / (hi - lo || 1)) * H} className="fan-start" />
      <polyline points={pts(balance)} className="growth-balance" />
      <polyline points={pts(equity)} className="growth-equity" />
    </svg>
  );
}

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

function Months({ returns }: { returns: Record<string, number> }) {
  const years = [...new Set(Object.keys(returns).map((k) => k.slice(0, 4)))].sort();
  return (
    <div className="scroll-x">
      <table className="table months">
        <thead><tr><th>Year</th>{MONTHS.map((m) => <th key={m}>{m}</th>)}</tr></thead>
        <tbody>
          {years.map((y) => (
            <tr key={y}>
              <th scope="row"><Term k="time">{y}</Term></th>
              {MONTHS.map((m, i) => {
                const v = returns[`${y}-${String(i + 1).padStart(2, "0")}`];
                return <td key={m}>{v === undefined ? "" : <Term k="monthly_return" className={`num ${v < 0 ? "loss" : v > 0 ? "gain" : ""}`}>{signed(v)}</Term>}</td>;
              })}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
