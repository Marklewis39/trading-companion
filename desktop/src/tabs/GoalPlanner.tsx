import { Target } from "lucide-react";
import { useEffect, useState } from "react";
import { api, ApiError } from "../api";
import { pct } from "../format";
import type { Fan, GoalNumber, GoalResult, ValidationRecord } from "../types";

const OBJECTIVES = [
  ["best_balance", "Best balance of profit and drawdown"],
  ["max_profit", "Most profit"],
  ["hit_target", "Best chance of the target"],
  ["safest", "Safest"],
] as const;

const FEAS_CLASS: Record<string, string> = { Realistic: "good", Ambitious: "mixed", Aggressive: "bad", Unrealistic: "bad" };

function fmt(n: GoalNumber): string {
  const v = n.value;
  if (Array.isArray(v)) return `${pct(v[0], 1)} to ${pct(v[1], 1)}`;
  if (n.format === "ret") return `${v >= 0 ? "+" : ""}${pct(v, 1)}`;
  if (n.format === "pct2") return pct(v, 2);
  if (n.format === "num") return Math.round(v).toString();
  return pct(v);
}

/** Percentile bands of equity over time: 5-95 light, 25-75 darker, the median as a line. */
export function FanChart({ fan, x = "days", label }: { fan: Fan; x?: "days" | "trades"; label: string }) {
  const xs = (fan[x] ?? []) as number[];
  if (xs.length < 2) return null;
  const W = 320, H = 120;
  const lo = Math.min(...fan.p5), hi = Math.max(...fan.p95);
  const sx = (v: number) => (v / xs[xs.length - 1]) * W;
  const sy = (v: number) => H - ((v - lo) / (hi - lo || 1)) * H;
  const band = (a: number[], b: number[]) =>
    [...a.map((v, i) => `${sx(xs[i])},${sy(v)}`), ...b.map((v, i) => `${sx(xs[i])},${sy(v)}`).reverse()].join(" ");
  return (
    <svg viewBox={`0 0 ${W} ${H}`} className="fan" role="img" aria-label={label}>
      <polygon points={band(fan.p5, fan.p95)} className="fan-outer" />
      <polygon points={band(fan.p25, fan.p75)} className="fan-inner" />
      <polyline points={fan.p50.map((v, i) => `${sx(xs[i])},${sy(v)}`).join(" ")} className="fan-median" />
      <line x1={0} x2={W} y1={sy(fan.p50[0])} y2={sy(fan.p50[0])} className="fan-start" />
    </svg>
  );
}

function Histogram({ edges, counts }: { edges: number[]; counts: number[] }) {
  const W = 320, H = 60, top = Math.max(...counts, 1), w = W / counts.length;
  return (
    <svg viewBox={`0 0 ${W} ${H}`} className="hist" role="img" aria-label={`Ending balance from ${edges[0]} to ${edges[edges.length - 1]}`}>
      {counts.map((c, i) => (
        <rect key={i} x={i * w + 0.5} width={w - 1} y={H - (c / top) * H} height={(c / top) * H} />
      ))}
    </svg>
  );
}

/** T15: capital, target, horizon, loss limit and objective in; odds, ranges and the best risk per trade out. */
export function GoalPlanner() {
  const [validated, setValidated] = useState<string[]>([]);
  const [strategy, setStrategy] = useState("");
  const [capital, setCapital] = useState("1000");
  const [target, setTarget] = useState("20");
  const [days, setDays] = useState("180");
  const [loss, setLoss] = useState("10");
  const [objective, setObjective] = useState<string>("best_balance");
  const [busy, setBusy] = useState(false);
  const [res, setRes] = useState<GoalResult | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    api<ValidationRecord[]>("/v1/validations").then(
      (r) => {
        const ids = [...new Set(r.map((a) => a.strategy))];
        setValidated(ids);
        setStrategy((s) => s || ids[0] || "");
      },
      () => setValidated([]),
    );
  }, []);
  const go = async () => {
    setBusy(true);
    setError("");
    try {
      setRes(await api<GoalResult>("/v1/goals", { method: "POST", body: {
        capital, target: Number(target) / 100, horizon_days: Number(days), max_loss: Number(loss) / 100, objective, strategies: [strategy],
      } }));
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "The simulation could not run");
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="card goal">
      <h2>Plan a goal</h2>
      {validated.length === 0 ? (
        <p className="muted small">Check a strategy for approval below first: the goal planner uses only its tested (out-of-sample) trades.</p>
      ) : (
        <div className="goal-form">
          <label>Strategy
            <select value={strategy} onChange={(e) => setStrategy(e.target.value)}>
              {validated.map((s) => <option key={s} value={s}>{s}</option>)}
            </select>
          </label>
          <label>Capital<input inputMode="decimal" value={capital} onChange={(e) => setCapital(e.target.value)} /></label>
          <label>Profit wanted (%)<input inputMode="decimal" value={target} onChange={(e) => setTarget(e.target.value)} /></label>
          <label>Within (days)<input inputMode="numeric" value={days} onChange={(e) => setDays(e.target.value)} /></label>
          <label>Most I accept to lose (%)<input inputMode="decimal" value={loss} onChange={(e) => setLoss(e.target.value)} /></label>
          <label>Aim for
            <select value={objective} onChange={(e) => setObjective(e.target.value)}>
              {OBJECTIVES.map(([v, t]) => <option key={v} value={v}>{t}</option>)}
            </select>
          </label>
          <button className="btn" onClick={go} disabled={busy || !strategy}>
            <Target size={16} aria-hidden /> {busy ? "Simulating…" : "Simulate the goal"}
          </button>
        </div>
      )}
      {error && <p className="loss small">{error}</p>}
      {res && <GoalReport res={res} />}
    </div>
  );
}

export function GoalReport({ res }: { res: GoalResult }) {
  const s = res.sizing;
  return (
    <div className="stack-s goal-report">
      <p className={`verdict-line ${FEAS_CLASS[res.feasibility.label] ?? "mixed"}`}>{res.feasibility.text}</p>
      <p className={s.refused ? "loss small" : "small"}>{s.reason}</p>
      {res.warnings.map((w) => <p key={w} className="muted small">{w}</p>)}
      <dl className="goal-numbers">
        {res.numbers.map((n) => (
          <div key={n.key}>
            <dt>{n.label}</dt>
            <dd><strong>{fmt(n)}</strong> <span className="muted small">{n.text}</span></dd>
          </div>
        ))}
      </dl>
      <h3>Balance over time</h3>
      <FanChart fan={res.fan} label="Account balance over the horizon: middle 50% and 90% of simulated futures" />
      <p className="muted small">Dark band: half the futures. Light band: nine in ten. Line: the typical one.</p>
      <h3>Where the balance ended</h3>
      <Histogram edges={res.histogram.edges} counts={res.histogram.counts} />
      <h3>If things are worse than the past</h3>
      <ul className="reasons">{res.stress.map((x) => <li key={x.key}>{x.text}</li>)}</ul>
      {res.suggestions.length > 0 && (
        <>
          <h3>Ideas</h3>
          <ul className="reasons">{res.suggestions.map((x) => <li key={x.text}>{x.text}</li>)}</ul>
        </>
      )}
      {res.sanity && <p className="warn-card small">{res.sanity.text}</p>}
      <details>
        <summary className="small">What bigger risk does (1%, 2%, 5%, 10% per trade)</summary>
        <div className="ruin-grid">
          {res.ruin.map((r) => (
            <div key={r.risk}>
              <FanChart fan={r.fan} x="trades" label={r.text} />
              <p className="muted small">{r.text}</p>
            </div>
          ))}
        </div>
      </details>
      <p className="muted small">{res.kelly_text}</p>
      <p className="muted small">{res.disclaimer}</p>
    </div>
  );
}
