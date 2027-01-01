import { FlaskConical, Play, RotateCcw, Send } from "lucide-react";
import { useEffect, useState } from "react";
import { api, ApiError } from "../api";
import { Dialog, ErrorNote, Help, OddsBar, Row, VerdictBadge } from "../components/bits";
import { isoDuration, money, parseDuration, pct } from "../format";
import { marketName, ReasonWithLesson, Term, useLearn } from "../learn";
import type { Plan, StrategyView, Suggestion } from "../types";

type Unit = "minutes" | "hours" | "days";

export interface PlanForm {
  symbol: string;
  capital: string;
  profit: string;
  amount: string;
  unit: Unit;
  direction: "auto" | "buy" | "sell";
  // T22: simulating an idea uses its own levels
  stop?: string;
  target?: string;
  idea?: string;
}

export const DEFAULT_FORM: PlanForm = { symbol: "XAUUSD", capital: "1000", profit: "20", amount: "8", unit: "hours", direction: "auto" };

export function formError(f: PlanForm): string | null {
  if (!f.symbol.trim()) return "Choose a market";
  const cap = Number(f.capital), prof = Number(f.profit), amt = Number(f.amount);
  if (!(cap > 0)) return "Capital must be more than 0";
  if (!(prof > 0)) return "Profit wanted must be more than 0";
  if (!(amt > 0)) return "Time limit must be more than 0";
  const minutes = f.unit === "days" ? amt * 1440 : f.unit === "hours" ? amt * 60 : amt;
  if (minutes < 10 || minutes > 90 * 1440) return "Time limit must be between 10 minutes and 90 days";
  return null;
}

export function PlanTab({ form, setForm, onSent, autoRun, simulateOnly = false }: { form: PlanForm; simulateOnly?: boolean; setForm: (f: PlanForm) => void; onSent: (msg: string) => void; autoRun?: number }) {
  const [plan, setPlan] = useState<Plan | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [confirm, setConfirm] = useState(false);
  const [usedRisk, setUsedRisk] = useState<string | undefined>(); // the half risk the user accepted for this plan
  const { plain, skill } = useLearn();

  const run = async (f: PlanForm = form, maxRisk?: string) => {
    const bad = formError(f);
    if (bad) return setError(bad);
    setBusy(true);
    setError(null);
    try {
      const p = await api<Plan>("/v1/planner/run", {
        body: {
          symbol: f.symbol.trim().toUpperCase(),
          capital: f.capital,
          target_profit: f.profit,
          time_limit: isoDuration(Number(f.amount), f.unit),
          direction: f.direction,
          ...(f.stop ? { stop: f.stop } : {}),
          ...(f.target ? { target: f.target } : {}),
          ...(maxRisk ? { max_risk: maxRisk } : {}),
        },
      });
      setPlan(p);
      setUsedRisk(maxRisk);
    } catch (e) {
      setPlan(null);
      setError(e instanceof ApiError ? e.message : "The core is not reachable");
    } finally {
      setBusy(false);
    }
  };

  useEffect(() => {
    if (autoRun) void run();
    // only when the parent asks (an idea's Simulate button); typing in the form never runs it
  }, [autoRun]);

  const send = async (paper: boolean) => {
    if (!plan) return;
    setBusy(true);
    setError(null);
    try {
      const r = await api<{ state: string; reasons: string[]; paper: boolean }>(`/v1/planner/${plan.id}:send`, {
        body: { paper, confirmed: !paper },
      });
      setConfirm(false);
      if (r.state === "rejected") setError(r.reasons.join("; ") || "The trade was refused");
      else {
        onSent(r.state === "suggested" ? "Shown as a suggestion only (Suggest mode): nothing was sent" : `${paper ? "Paper" : "Real"} trade ${r.state}`);
        setPlan(null);
      }
    } catch (e) {
      setConfirm(false);
      setError(e instanceof ApiError ? e.message : "The core is not reachable");
    } finally {
      setBusy(false);
    }
  };

  const apply = (s: Suggestion) => {
    const f = { ...form };
    if (s.target_profit) f.profit = String(Number(s.target_profit));
    if (s.time_limit) {
      const d = parseDuration(s.time_limit);
      if (d) Object.assign(f, { amount: String(d.amount), unit: d.unit });
    }
    if (s.direction === "buy" || s.direction === "sell" || s.direction === "auto") f.direction = s.direction;
    setForm(f);
    void run(f, usedRisk);
  };

  const set = (k: keyof PlanForm) => (e: { target: { value: string } }) => setForm({ ...form, [k]: e.target.value } as PlanForm);

  return (
    <div className="stack">
      <form className="card stack" onSubmit={(e) => (e.preventDefault(), void run())} aria-label="Trade planner">
        <h2>Plan a trade</h2>
        {form.idea && (
          <p className="note small">
            Using the idea from {form.idea}: stop {form.stop}, target {form.target}.{" "}
            <button type="button" className="link" onClick={() => setForm({ ...form, stop: undefined, target: undefined, idea: undefined })}>
              Let the planner choose
            </button>
          </p>
        )}
        <label>
          Market <Help text="Gold is XAUUSD, euro-dollar is EURUSD. Broker suffixes like .m are found automatically." />
          <input value={form.symbol} onChange={set("symbol")} list="markets" autoComplete="off" />
          <datalist id="markets">
            {["XAUUSD", "EURUSD", "GBPUSD", "US30", "BTCUSD"].map((m) => (
              <option key={m} value={m} />
            ))}
          </datalist>
        </label>
        <div className="two">
          <label>
            Capital for this trade <Help text="The money you set aside for this trade. Risk is measured against it." />
            <input inputMode="decimal" value={form.capital} onChange={set("capital")} />
          </label>
          <label>
            Profit wanted <Help text="Money you hope to make, after costs." />
            <input inputMode="decimal" value={form.profit} onChange={set("profit")} />
          </label>
        </div>
        <div className="two">
          <label>
            Time limit
            <div className="join">
              <input inputMode="numeric" value={form.amount} onChange={set("amount")} aria-label="Time limit amount" />
              <select value={form.unit} onChange={set("unit")} aria-label="Time limit unit">
                <option value="minutes">min</option>
                <option value="hours">hours</option>
                <option value="days">days</option>
              </select>
            </div>
          </label>
          <label>
            Direction <Help text="The bot checks every strategy that fits this market and time limit, picks the best setup and uses its direction, stop and target. Or choose yourself." />
            <select value={form.direction} onChange={set("direction")}>
              <option value="auto">Analyse and pick the best strategy</option>
              <option value="buy">Buy (price goes up)</option>
              <option value="sell">Sell (price goes down)</option>
            </select>
          </label>
        </div>
        <button className="btn btn-primary" disabled={busy} type="submit">
          <FlaskConical size={18} aria-hidden /> {busy && !plan ? "Simulating…" : "Fill in & simulate"}
        </button>
      </form>

      {!plan && <ErrorNote text={error} />}

      {plan && (
        <section className={`card stack result result-${plan.verdict}`} aria-label="Plan result">
          <div className="result-head">
            <div>
              <div className="big">
                {plan.side ? plan.side.toUpperCase() : "NO TRADE"} {plan.symbol}
              </div>
              <div className="muted small">{plan.direction_reason}</div>
            </div>
            <VerdictBadge verdict={plan.verdict} />
          </div>

          {plan.strategies?.picked && (
            <div className={`note stack-s small${plan.strategies.picked.proven ? "" : " note-warn"}`} aria-label="Strategy picked">
              <strong>Strategy: {plan.strategies.picked.name}</strong>
              <ul className="reasons">
                {plan.strategies.picked.why.map((w) => (
                  <li key={w}>{w}</li>
                ))}
              </ul>
              <span>{plan.strategies.picked.test}</span>
            </div>
          )}

          {plan.recovery && (
            <div className="note stack-s small">
              <span>{plan.recovery.text}</span>
              <button type="button" className="btn btn-ghost" disabled={busy} onClick={() => void run(form, plan.recovery?.max_risk)}>
                Plan with half risk ({money(plan.recovery.max_risk, plan.currency)})
              </button>
            </div>
          )}

          {plan.side && plan.verdict !== "blocked" && (
            <>
              {plain ? (
                <PlainLevels plan={plan} />
              ) : (
                <div className="levels">
                  <Row label="Entry" term="entry" help="Price the trade starts at (current price plus spread for a buy)">{plan.entry}</Row>
                  <Row label="Stop-loss" term="stop_loss" help={plan.explain.stop ?? "Your exit if the trade goes wrong"}>{plan.stop}</Row>
                  <Row label="Target" term="take_profit" help={plan.explain.target ?? "Where the bot takes the profit"}>{plan.target}</Row>
                  <Row label="Size" term="lots" help={plan.explain.lots}>{plan.lots} lots</Row>
                </div>
              )}
              <div className="money-strip">
                <div>
                  <div className="muted small">If wrong you lose</div>
                  <Term k="risk_money"><div className="num loss">{money(plan.risk_money, plan.currency)}</div></Term>
                  <div className="muted small"><Term k="risk_pct">{pct(Number(plan.risk_money) / Number(form.capital), 1)}</Term> of capital</div>
                </div>
                <div>
                  <div className="muted small">If right you make</div>
                  <Term k="reward_money"><div className="num gain">{money(plan.reward_money, plan.currency)}</div></Term>
                  <div className="muted small">after <Term k="costs">{money(plan.costs, plan.currency)}</Term> costs</div>
                </div>
              </div>
            </>
          )}

          {plan.sim && (
            <div className="stack-s">
              <OddsBar label="Target reached first" value={plan.sim.p_target} kind="good" range={plan.sim.p_target_range} />
              <OddsBar label="Stop hit first" value={plan.sim.p_stop} kind="bad" />
              <OddsBar label="Neither by the time limit" value={plan.sim.p_timeout} kind="neutral" />
              <Row label="Average result per trade" term="expected_value" help="Expected value after costs over many repeats of this plan">
                <span className={Number(plan.sim.ev) >= 0 ? "gain" : "loss"}>{money(plan.sim.ev, plan.currency, true)}</span>
              </Row>
              <Row label="Needed to break even" term="breakeven" help="Share of trades this plan must win just to cover losses and costs">
                {pct(plan.sim.breakeven)}
              </Row>
            </div>
          )}

          <ul className="reasons">
            {[...plan.reasons, ...plan.warnings].map((r) => (
              <li key={r}>
                <ReasonWithLesson reason={r} />
              </li>
            ))}
          </ul>

          {((plan.chart && plan.chart.length > 0) || plan.market) && (
            <div className="stack-s">
              <h3>What the chart shows</h3>
              {plan.market && <p className="market">{plan.market}</p>}
              <ul className="reasons">
                {(plan.chart ?? []).map((c) => (
                  <li key={c}>{c}</li>
                ))}
              </ul>
            </div>
          )}

          {plan.strategies && skill !== "Beginner" && <StrategiesBox view={plan.strategies} />}

          {plan.suggestions.length > 0 && (
            <div className="stack-s">
              <h3>What would improve it</h3>
              {plan.suggestions.map((s) => (
                <button key={s.text} className="btn btn-ghost suggestion" onClick={() => apply(s)} disabled={busy}>
                  <RotateCcw size={16} aria-hidden /> {s.text} <Term k="odds" className="num">→ {pct(s.p_target)}</Term>
                </button>
              ))}
            </div>
          )}

          <ErrorNote text={error} />
          {simulateOnly && <p className="muted small">To place this trade, plan it in the app.</p>}
          <div className="actions">
            {!simulateOnly && plan.verdict !== "blocked" && plan.side && (
              <>
                <button className="btn btn-primary" onClick={() => void send(true)} disabled={busy}>
                  <Play size={18} aria-hidden /> Paper-trade it
                </button>
                {plan.venue === "live" && (
                  <button className="btn btn-danger-outline" onClick={() => setConfirm(true)} disabled={busy}>
                    <Send size={18} aria-hidden /> Place real trade
                  </button>
                )}
              </>
            )}
            <button className="btn btn-ghost" onClick={() => void run()} disabled={busy}>
              <RotateCcw size={18} aria-hidden /> Simulate again
            </button>
            <button className="btn btn-ghost" onClick={() => setPlan(null)} disabled={busy}>
              Cancel
            </button>
          </div>
        </section>
      )}

      {confirm && plan && (
        <Dialog title="Place a real trade?" onClose={() => setConfirm(false)}>
          <p>{plan.confirmation}</p>
          <p className="note note-warn">This uses real money. You can lose {money(plan.risk_money, plan.currency)} or more if price gaps through the stop.</p>
          <div className="actions">
            <button className="btn btn-danger" onClick={() => void send(false)} disabled={busy}>
              Yes, place it
            </button>
            <button className="btn btn-ghost" onClick={() => setConfirm(false)} autoFocus>
              No, go back
            </button>
          </div>
        </Dialog>
      )}
    </div>
  );
}

const VERDICT_TEXT: Record<StrategyView["verdict"], string> = {
  trade: "Strategies lean",
  no_trade: "Strategies disagree: no trade",
  none: "No strategy has a setup here",
};

/** T30 "Explain like I'm new": the levels as plain sentences. */
function PlainLevels({ plan }: { plan: Plan }) {
  const name = marketName(plan.symbol);
  const buy = plan.side === "buy";
  return (
    <ul className="plain">
      <li>
        The trade starts at <Term k="entry">{plan.entry}</Term>.
      </li>
      <li>
        If {name} {buy ? "falls" : "rises"} to <Term k="stop_loss">{plan.stop}</Term>, the trade closes automatically, losing
        about <Term k="risk_money">{money(plan.risk_money, plan.currency)}</Term>.
      </li>
      <li>
        If it {buy ? "rises" : "falls"} to <Term k="take_profit">{plan.target}</Term>, it closes with about{" "}
        <Term k="reward_money">{money(plan.reward_money, plan.currency)}</Term> profit after costs.
      </li>
      <li>
        The size, <Term k="lots">{plan.lots} lots</Term>, is chosen so that a loss stays within your risk rule.
      </li>
    </ul>
  );
}

/** T12: what the tested strategy library says, with each setup's reasons. Paper only until the validation lab. */
function StrategiesBox({ view }: { view: StrategyView }) {
  return (
    <div className="stack-s strategies">
      <h3>
        {VERDICT_TEXT[view.verdict]}
        {view.verdict === "trade" && view.side ? ` ${view.side}` : ""}
      </h3>
      <p className="muted small">{view.reason}</p>
      {view.range && (
        <p className="small" title={view.range.coverage != null ? `Past ranges held ${Math.round(view.range.coverage * 100)}% of the time` : undefined}>
          <Term k="price_range">{view.range.text}</Term>
        </p>
      )}
      {view.signals.slice(0, 4).map((s) => (
        <details key={s.id + s.side} className="strategy">
          <summary>
            <span className={s.side === "buy" ? "gain" : "loss"}>{s.side === "buy" ? "Buy" : "Sell"}</span> {s.name}{" "}
            <span className="muted small">
              {s.grade} evidence · {s.status === "approved" ? "approved" : "paper only"}
            </span>
            {s.p_win && (
              <Term k="p_win" className={"p-win" + (s.skipped ? " loss" : "")}>
                {" "}
                {s.p_win.band} chance
              </Term>
            )}
          </summary>
          {s.p_win && <p className="muted small">{s.p_win.text}</p>}
          {s.skipped && <p className="loss small">{s.skipped}</p>}
          <ul className="reasons">
            {s.rationale.map((r) => (
              <li key={r}>{r}</li>
            ))}
          </ul>
          {s.exit_plan && <p className="muted small">Exit: {s.exit_plan}</p>}
        </details>
      ))}
    </div>
  );
}
