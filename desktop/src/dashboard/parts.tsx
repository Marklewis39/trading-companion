// T22 building blocks: risk ring, evidence badge, probability band, trade ticket, stat tile.
import { ShieldAlert, ShieldCheck, ShieldQuestion } from "lucide-react";
import type { ReactNode } from "react";
import { money, pct } from "../format";
import { Term } from "../learn";
import type { ProbEstimate, StrategySignal, Ticket } from "../types";

/** A labelled number with its glossary popover. */
export function Stat({ label, term, children, sub }: { label: string; term: string; children: ReactNode; sub?: ReactNode }) {
  return (
    <div className="stat">
      <div className="muted small">{label}</div>
      <Term k={term} className="num stat-value">
        {children}
      </Term>
      {sub && <div className="muted small">{sub}</div>}
    </div>
  );
}

/** How much of today's loss limit is used, as a ring with the share written inside (not colour alone). */
export function RiskRing({ used, label }: { used: number; label: string }) {
  const r = 30, c = 2 * Math.PI * r, u = Math.max(0, Math.min(1, used));
  const level = u >= 0.8 ? "bad" : u >= 0.5 ? "warn" : "good";
  return (
    <svg viewBox="0 0 76 76" className={`ring ring-${level}`} role="img" aria-label={label}>
      <circle cx="38" cy="38" r={r} className="ring-track" />
      <circle cx="38" cy="38" r={r} className="ring-fill" strokeDasharray={`${u * c} ${c}`} transform="rotate(-90 38 38)" />
      <text x="38" y="42" textAnchor="middle" className="ring-text">
        {pct(u)}
      </text>
    </svg>
  );
}

const GRADE: Record<StrategySignal["grade"], { text: string; icon: typeof ShieldCheck }> = {
  strong: { text: "Strong evidence", icon: ShieldCheck },
  moderate: { text: "Moderate evidence", icon: ShieldQuestion },
  experimental: { text: "Experimental", icon: ShieldAlert },
};

export function EvidenceBadge({ grade }: { grade: StrategySignal["grade"] }) {
  const g = GRADE[grade];
  const Icon = g.icon;
  return (
    <span className={`badge evidence evidence-${grade}`}>
      <Icon size={14} aria-hidden /> {g.text}
    </span>
  );
}

const METHOD: Record<ProbEstimate["method"], string> = {
  metalabel: "learned from past setups",
  baserate: "this strategy's past win rate",
  montecarlo: "price simulation",
};

/** T27 format: 5-point band · sample size · breakeven after costs · method. */
export function ProbabilityBand({ p }: { p: ProbEstimate }) {
  const ok = p.low > p.breakeven_after_costs;
  return (
    <div className="prob">
      <div className="prob-track" aria-hidden>
        <div className="prob-band" style={{ left: `${p.low * 100}%`, width: `${Math.max(1, (p.high - p.low) * 100)}%` }} />
        <div className="prob-be" style={{ left: `${p.breakeven_after_costs * 100}%` }} />
      </div>
      <div className="small">
        <Term k="p_win">
          <strong>{p.band}</strong> chance of a win after costs
        </Term>{" "}
        · <Term k="sample_size">{p.n.toLocaleString("en-US")} similar setups</Term> · needs{" "}
        <Term k="breakeven">{pct(p.breakeven_after_costs)}</Term> to break even · {METHOD[p.method]}
        {!ok && <span className="warn-text"> · the cautious end is below break-even</span>}
      </div>
    </div>
  );
}

/** The trade ticket breakdown, always in the same order (T22 spec, videos 6, 7 and 9). */
export function TicketLines({ t, currency }: { t: Ticket; currency: string }) {
  if (!t.ok) {
    return (
      <ol className="ticket">
        <li>
          Wrong if price reaches <Term k="stop_loss">{t.stop}</Term>.
        </li>
        <li className="loss">{t.problem}</li>
      </ol>
    );
  }
  return (
    <ol className="ticket" aria-label="Trade ticket">
      <li>
        Wrong if price reaches <Term k="stop_loss">{t.stop}</Term>.
      </li>
      <li>
        Cost of this trade if wrong: <Term k="risk_money">{money(t.risk, currency)}</Term> (
        <Term k="risk_pct">{pct(t.risk_pct, 2)}</Term>) = <Term k="r_multiple">1R</Term>.
      </li>
      <li>
        <Term k="risk_money">{money(t.risk, currency)}</Term> ÷ <Term k="pip">{t.stop_pips} pips</Term> ={" "}
        <Term k="pip_value">{money(t.per_pip, currency)}/pip</Term> → <Term k="lots">{t.lots} lots</Term>.
      </li>
      <li>
        Capital used: margin <Term k="margin">{money(t.margin, currency)}</Term> on a position worth{" "}
        <Term k="notional">{money(t.notional, t.notional_ccy)}</Term>. This is not your risk.
      </li>
      <li>
        Target <Term k="r_multiple">{t.r?.toFixed(1)}R</Term> → needs to win <Term k="breakeven">{pct(t.breakeven)}</Term> of the
        time after costs.
      </li>
    </ol>
  );
}
