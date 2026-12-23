// T12/T23: the user's own trading plan, started from a template. The core checks it and shows its ideas next to the
// built-in strategies; like them it stays on paper until the validation lab approves it.
import { useEffect, useState } from "react";
import { api } from "../api";
import type { TradingPlan } from "../types";

const RULES: Record<string, (c: Record<string, unknown>) => string> = {
  close_above_ema: (c) => `Price closes above its ${c.n}-candle average`,
  rsi_below: (c) => `RSI(${c.n}) is under ${c.level}: a short dip`,
  breakout_high: (c) => `Price closes above the highest of the last ${c.n} candles`,
  regime: () => "The market is in an uptrend",
  at_support: (c) => `Price is at a support zone touched at least ${c.min_touches} times`,
  candle: () => "A bullish reversal candle appears",
};

export function TradingPlanCard({ plan, save }: { plan?: Partial<TradingPlan>; save: (plan: TradingPlan | Record<string, never>) => Promise<boolean> }) {
  const [templates, setTemplates] = useState<TradingPlan[]>([]);
  useEffect(() => void api<TradingPlan[]>("/v1/strategies/templates").then(setTemplates, () => setTemplates([])), []);
  const mine = plan?.name ? (plan as TradingPlan) : null;

  // the app keeps a fixed stop and target and sizes every trade by the user's own limits, so a plan promises no more
  const start = (t: TradingPlan) =>
    save({ ...t, exit: { mode: "fixed_R", r: 2 }, management: "set_and_forget", risk: { max_trades_per_day: t.risk.max_trades_per_day } });

  return (
    <div className="stack-s">
      <fieldset className="stack-s">
        <legend>Start from</legend>
        <label className={`mode ${mine ? "" : "mode-on"}`}>
          <input type="radio" name="tplan" checked={!mine} onChange={() => void save({})} /> No plan for now
        </label>
        {templates.map((t) => (
          <label key={t.name} className={`mode ${mine?.name === t.name ? "mode-on" : ""}`}>
            <input type="radio" name="tplan" checked={mine?.name === t.name} onChange={() => void start(t)} /> <strong>{t.name}</strong>
          </label>
        ))}
      </fieldset>
      {mine && (
        <div className="stack-s" aria-label="Your plan">
          <h2>When to enter</h2>
          <ul className="small steps">
            {mine.entry.map((c) => (
              <li key={c.if}>{RULES[c.if]?.(c) ?? c.if.replace(/_/g, " ")}</li>
            ))}
          </ul>
          <h2>When to exit</h2>
          <label>
            Target: {mine.exit.r ?? 2} times what you risk
            <input type="range" min={1} max={4} step={0.5} value={mine.exit.r ?? 2} onChange={(e) => void save({ ...mine, exit: { mode: "fixed_R", r: Number(e.target.value) } })} />
          </label>
          <h2>While the trade is open</h2>
          <p className="small">Leave the stop and target alone. The stop goes {mine.stop.mode === "swing" ? "just below the last low" : `${mine.stop.mult ?? 1.5} normal candle ranges away`}.</p>
          <h2>Risk</h2>
          <label>
            Most trades a day in one market: {mine.risk.max_trades_per_day}
            <input type="range" min={1} max={5} step={1} value={mine.risk.max_trades_per_day} onChange={(e) => void save({ ...mine, risk: { max_trades_per_day: Number(e.target.value) } })} />
          </label>
          <p className="small muted">Trade size follows your own limits. This plan has not been tested on past prices, so it can only trade on paper.</p>
        </div>
      )}
    </div>
  );
}
