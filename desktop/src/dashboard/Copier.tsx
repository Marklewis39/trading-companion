// T19: follow the trader whose account is open in MT5, with paper money only. Shows our result next to the trader's,
// and every trade that was skipped with the reason.
import { Pause, Play, Square, Trash2, Users } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { api, ApiError } from "../api";
import { money, pct } from "../format";
import { Term } from "../learn";
import type { CopyEvent, CopyRow } from "../types";
import { Stat } from "./parts";

const STATUS = {
  active: { cls: "level-green", text: "Copying" },
  paused: { cls: "level-amber", text: "Paused" },
  stopped: { cls: "level-unknown", text: "Stopped" },
} as const;
const KIND: Record<CopyEvent["kind"], string> = { copied: "Copied", skipped: "Skipped", changed: "Changed", closed: "Closed", status: "Status" };
const why = (e: unknown, other: string) => (e instanceof ApiError ? e.message : other);

export function Copier({ every = 3000 }: { every?: number }) {
  const [rows, setRows] = useState<CopyRow[]>([]);
  const load = useCallback(() => {
    api<CopyRow[]>("/v1/copy/copies").then(setRows, () => undefined);
  }, []);
  useEffect(() => {
    load();
    const t = setInterval(load, every);
    return () => clearInterval(t);
  }, [load, every]);
  return (
    <>
      <StartCopy onStarted={load} />
      {rows.map((c) => <CopyCard key={c.id} c={c} onChange={load} />)}
    </>
  );
}

function StartCopy({ onStarted }: { onStarted: () => void }) {
  const [name, setName] = useState("");
  const [share, setShare] = useState("5");
  const [mode, setMode] = useState("equity_ratio");
  const [multiplier, setMultiplier] = useState("1");
  const [lots, setLots] = useState("0.01");
  const [risk, setRisk] = useState("1");
  const [limit, setLimit] = useState("15");
  const [existing, setExisting] = useState(false);
  const [unproven, setUnproven] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const part = (v: string) => Number(v.replace(",", ".")) / 100;
  const start = async () => {
    setBusy(true);
    setError("");
    try {
      const size = mode === "fixed" ? { fixed_lots: lots } : mode === "risk" ? { risk: part(risk) } : { multiplier };
      await api("/v1/copy/copies", {
        method: "POST",
        body: { name: name.trim() || "Open MT5 account", accept_unproven: unproven, settings: { allocation: part(share), max_drawdown: part(limit), copy_existing: existing, mode, ...size } },
      });
      onStarted();
    } catch (e) {
      setError(why(e, "Copying could not start"));
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="card stack-s">
      <h2>Follow a trader with paper money</h2>
      <p className="muted small">
        Log MetaTrader 5 in with the investor (read-only) password the trader gave you. Never type it here. The app checks the trader again, then
        copies new trades into your paper account. No real order is ever sent, and your own risk limits always apply.
      </p>
      <div className="goal-form">
        <label>Name for this copy<input value={name} maxLength={60} onChange={(e) => setName(e.target.value)} /></label>
        <label>Share of your paper account (%, 20 at most)<input inputMode="decimal" value={share} onChange={(e) => setShare(e.target.value)} /></label>
        <label>Trade size
          <select value={mode} onChange={(e) => setMode(e.target.value)}>
            <option value="equity_ratio">In proportion to the trader's account</option>
            <option value="risk">A fixed risk at the trader's stop</option>
            <option value="fixed">Always the same size</option>
          </select>
        </label>
        {mode === "equity_ratio" && <label>Multiplier (2 at most)<input inputMode="decimal" value={multiplier} onChange={(e) => setMultiplier(e.target.value)} /></label>}
        {mode === "risk" && <label>Risk per trade (% of that share, 2 at most)<input inputMode="decimal" value={risk} onChange={(e) => setRisk(e.target.value)} /></label>}
        {mode === "fixed" && <label>Lots per trade<input inputMode="decimal" value={lots} onChange={(e) => setLots(e.target.value)} /></label>}
        <label>Stop copying after losing (% of that share)<input inputMode="decimal" value={limit} onChange={(e) => setLimit(e.target.value)} /></label>
      </div>
      <label className="check"><input type="checkbox" checked={existing} onChange={(e) => setExisting(e.target.checked)} /> Also copy trades that are already open</label>
      <label className="check"><input type="checkbox" checked={unproven} onChange={(e) => setUnproven(e.target.checked)} /> Start even if the trader is rated Watch (not proven). Avoid is always refused.</label>
      <div className="copy-row">
        <button className="btn btn-primary" disabled={busy} onClick={() => void start()}>
          <Users size={16} aria-hidden /> {busy ? "Checking the trader…" : "Start copying on paper"}
        </button>
      </div>
      {error && <p className="loss small" role="alert">{error}</p>}
    </div>
  );
}

export function CopyCard({ c, onChange }: { c: CopyRow; onChange: () => void }) {
  const [ending, setEnding] = useState(false);
  const [error, setError] = useState("");
  const act = async (path: string, method: "POST" | "DELETE" = "POST", body?: unknown) => {
    setError("");
    setEnding(false);
    try {
      await api(`/v1/copy/copies/${c.id}${path}`, { method, ...(body ? { body } : {}) });
      onChange();
    } catch (e) {
      setError(why(e, "That did not work"));
    }
  };
  const st = STATUS[c.status];
  const cash = (v: string, sign = true) => money(Number(v), c.currency, sign);
  return (
    <section className="card stack-s" aria-label={`Copy of ${c.name}`}>
      <div className="copy-row">
        <h2>{c.name}</h2>
        <span className={`badge ${st.cls}`}>{st.text}</span>
        <span className="badge level-unknown">Paper</span>
        <span className="spacer" />
        {c.status === "active" && <button className="btn btn-ghost" onClick={() => void act(":pause")}><Pause size={16} aria-hidden /> Pause</button>}
        {c.status === "paused" && <button className="btn btn-ghost" onClick={() => void act(":resume")}><Play size={16} aria-hidden /> Resume</button>}
        {(c.status !== "stopped" || c.open > 0) && !ending && <button className="btn btn-ghost" onClick={() => setEnding(true)}><Square size={16} aria-hidden /> Stop</button>}
        {c.status === "stopped" && c.open === 0 && (
          <button className="icon-btn" aria-label={`Remove the copy of ${c.name}`} onClick={() => void act("", "DELETE")}><Trash2 size={16} /></button>
        )}
      </div>
      {ending && (
        <div className="copy-row" role="group" aria-label="Stop copying">
          <span className="small">Stop following this trader?</span>
          <button className="btn btn-ghost" onClick={() => void act(":stop", "POST", { close: true })}>Stop and close the copies</button>
          {c.status !== "stopped" && <button className="btn btn-ghost" onClick={() => void act(":stop", "POST", { close: false })}>Stop, keep them with their stops</button>}
          <button className="btn btn-ghost" onClick={() => setEnding(false)}>Keep copying</button>
        </div>
      )}
      {error && <p className="loss small" role="alert">{error}</p>}
      {c.trouble && <p className="warn-card small" role="status">{c.trouble}</p>}
      {c.status !== "active" && c.reason && <p className="warn-card small">{c.reason}</p>}
      {c.warnings.map((w) => <p key={w} className="warn-card small">{w}</p>)}
      <div className="copy-stats">
        <Stat label="Result" term="copy_result" sub="open trades included"><span className={Number(c.result) < 0 ? "loss" : Number(c.result) > 0 ? "gain" : ""}>{cash(c.result)}</span></Stat>
        <Stat label="Money set aside" term="copied_money" sub={`${pct(Number(c.settings.allocation))} of the account`}>{cash(c.money, false)}</Stat>
        <Stat label="Copied" term="copied_trades" sub={`${c.open} still open, ${c.skipped} skipped`}>{c.copied}</Stat>
        <Stat label="Entry difference" term="entry_gap" sub="minus: it cost you">{cash(String(-Number(c.slippage)))}</Stat>
      </div>
      {c.copied > 0 && (
        <p className="small">
          Closed trades: yours <Term k="copy_result" className="num">{cash(c.finished_result)}</Term>; at the trader's own prices{" "}
          <Term k="copy_result" className="num">{cash(c.trader_result)}</Term>.
        </p>
      )}
      {c.watch && <p className="muted small">{c.watch}</p>}
      <h3>What happened</h3>
      <div className="scroll-x">
        <table className="table">
          <thead><tr><th>Time</th><th>Market</th><th>What</th><th>Trader's price</th><th>Your price</th><th>Effect</th></tr></thead>
          <tbody>
            {c.events.map((e, i) => (
              <tr key={`${e.at}-${i}`}>
                <td><Term k="time">{new Date(e.at).toLocaleString([], { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" })}</Term></td>
                <td>{e.symbol}</td>
                <td><strong>{KIND[e.kind]}.</strong> {e.text}</td>
                <td>{e.trader_price && <Term k="price" className="num">{e.trader_price}</Term>}</td>
                <td>{e.our_price && <Term k="price" className="num">{e.our_price}</Term>}</td>
                <td>{e.cost && <Term k="entry_gap" className="num">{cash(String(-Number(e.cost)))}</Term>}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}
