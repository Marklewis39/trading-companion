// T26: strategies the bot runs by itself at every candle close. The permission mode decides what happens with a signal.
import { useEffect, useState } from "react";
import { api, ApiError } from "../api";
import type { AutopilotView } from "../types";
import { ErrorNote } from "./bits";

const ALL = ["M15", "M30", "H1", "H4", "D1"];

export function AutopilotCard() {
  const [view, setView] = useState<AutopilotView | null>(null);
  const [strategy, setStrategy] = useState("");
  const [symbol, setSymbol] = useState("XAUUSD");
  const [tf, setTf] = useState("");
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const load = () => void api<AutopilotView>("/v1/autopilot").then(setView, () => setView(null));
    load();
    const t = setInterval(load, 30_000);
    return () => clearInterval(t);
  }, []);

  const send = async (path: string, body: object) => {
    setError(null);
    try {
      setView(await api<AutopilotView>(path, { body }));
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "The core is not reachable");
    }
  };

  if (!view) return null;
  const picked = view.choices.find((c) => c.id === strategy);
  const frames = picked?.timeframes.length ? picked.timeframes : ALL;
  return (
    <section className="card stack-s" aria-label="Strategies that run by themselves">
      <h2>Strategies that run by themselves</h2>
      <p className="small muted">
        At every candle close the bot applies the strategy's rules. In Paper mode its signals become practice trades. A strategy that has not passed the validation lab stays in the practice account in every mode.
      </p>
      {view.running.length === 0 && <p className="small">None is running.</p>}
      {view.running.map((j) => (
        <div key={j.key} className="stack-s jobrow">
          <div className="row">
            <strong>
              {j.name} · {j.symbol} · {j.timeframe}
            </strong>
            <button className="btn btn-ghost" onClick={() => void send("/v1/autopilot:remove", { strategy: j.strategy, symbol: j.symbol, timeframe: j.timeframe })} aria-label={`Stop ${j.name} on ${j.symbol}`}>
              Stop
            </button>
          </div>
          <span className="small muted">{j.approved ? "Approved by the validation lab. " : "Practice only: not approved yet. "}{j.last}</span>
        </div>
      ))}
      <label>
        Strategy
        <select value={strategy} onChange={(e) => (setStrategy(e.target.value), setTf(""))}>
          <option value="" disabled>Choose…</option>
          {view.choices.map((c) => (
            <option key={c.id} value={c.id}>{c.name}</option>
          ))}
        </select>
      </label>
      <label>
        Market
        <input value={symbol} onChange={(e) => setSymbol(e.target.value)} />
      </label>
      <label>
        Candle length
        <select value={tf} onChange={(e) => setTf(e.target.value)}>
          <option value="" disabled>Choose…</option>
          {frames.map((f) => (
            <option key={f} value={f}>{f}</option>
          ))}
        </select>
      </label>
      <button className="btn" disabled={!strategy || !tf || !symbol.trim()} onClick={() => void send("/v1/autopilot", { strategy, symbol: symbol.trim(), timeframe: tf })}>
        Run this strategy
      </button>
      <p className="small muted">Stopping a strategy leaves its open trades with their stop and target.</p>
      <ErrorNote text={error} />
    </section>
  );
}
