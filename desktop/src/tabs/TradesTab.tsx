import { Check, Crosshair, ShieldCheck, X } from "lucide-react";
import { useEffect, useState } from "react";
import { api, ApiError } from "../api";
import { Dialog, Empty, ErrorNote, Help, Row } from "../components/bits";
import { ManualCard } from "../components/ManualCard";
import { money, until } from "../format";
import { lessonName, marketName, Term, useLearn } from "../learn";
import type { Debrief, OrderRow, PositionRow } from "../types";

/** Trades that wait for the user's OK: here and in the browser extension (T24). */
export function Approvals({ items, act }: { items: OrderRow[]; act: (path: string) => Promise<void> }) {
  return (
    <>
      {items.map((o) => (
        <section key={o.client_order_id} className="card stack-s approval" aria-label="Waiting for your OK">
          <strong>Waiting for your OK</strong>
          <div>
            {o.intent.side.toUpperCase()} <Term k="lots">{o.intent.lots}</Term> {o.intent.symbol}, stop{" "}
            <Term k="stop_loss">{o.intent.stop_loss ?? "—"}</Term>, target <Term k="take_profit">{o.intent.take_profit ?? "—"}</Term>
          </div>
          {o.approval_expires_at && (
            <div className="muted small">
              Expires <Term k="time">{until(o.approval_expires_at)}</Term>
            </div>
          )}
          <div className="actions">
            <button className="btn btn-primary" onClick={() => void act(`/v1/approvals/${o.client_order_id}:approve`)}>
              <Check size={18} aria-hidden /> Approve
            </button>
            <button className="btn btn-ghost" onClick={() => void act(`/v1/approvals/${o.client_order_id}:reject`)}>
              <X size={18} aria-hidden /> Skip
            </button>
          </div>
        </section>
      ))}
    </>
  );
}

export function TradesTab({ positions, approvals, refresh }: { positions: PositionRow[] | null; approvals: OrderRow[]; refresh: () => void }) {
  const [error, setError] = useState<string | null>(null);
  const [closing, setClosing] = useState<PositionRow | null>(null);
  const [closeLots, setCloseLots] = useState("");
  const [tighten, setTighten] = useState<PositionRow | null>(null);
  const [newStop, setNewStop] = useState("");
  const [debriefs, setDebriefs] = useState<Debrief[]>([]);
  const { plain } = useLearn();
  const open = positions?.length ?? 0;
  useEffect(() => {
    api<Debrief[]>("/v1/journal/debriefs?limit=5").then(setDebriefs, () => setDebriefs([]));
  }, [open]);

  const act = async (path: string, body?: unknown) => {
    setError(null);
    try {
      await api(path, { method: "POST", body: body ?? {} });
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "The core is not reachable");
    }
    refresh();
  };

  return (
    <div className="stack">
      <ErrorNote text={error} />
      <Approvals items={approvals} act={act} />
      <ManualCard refresh={refresh} />

      {positions === null ? (
        <Empty>Loading trades…</Empty>
      ) : positions.length === 0 ? (
        <Empty>No open trades. Plan one in the Plan tab; paper trades appear here too.</Empty>
      ) : (
        positions.map((p) => {
          const pnl = p.pnl === null ? null : Number(p.pnl);
          return (
            <section key={p.id} className="card stack-s" aria-label={`${p.symbol} position`}>
              <div className="watch-top">
                <strong>
                  {p.side.toUpperCase()} <Term k="lots">{p.lots}</Term> {p.symbol}
                </strong>
                <Term k="pnl" className={`num ${pnl === null ? "" : pnl >= 0 ? "gain" : "loss"}`}>
                  {money(p.pnl, p.currency, true)}
                </Term>
              </div>
              <div className="muted small">
                {p.venue === "paper" ? "Paper" : "Real"} · {p.managed ? "opened by the bot" : "opened by you"}
              </div>
              <Row label="Opened at" term="entry">{p.open_price}</Row>
              <Row label="Now" term="price">{p.price}</Row>
              <Row label="Stop-loss" term="stop_loss" help="Your exit if the trade goes wrong. It can only be moved closer, never further away.">
                {p.stop_loss ?? <span className="loss">none!</span>}
              </Row>
              {p.to_stop && <Row label="Distance to stop" term="distance">{p.to_stop}</Row>}
              <Row label="Target" term="take_profit">{p.take_profit ?? "—"}</Row>
              {p.to_target && <Row label="Distance to target" term="distance">{p.to_target}</Row>}
              {plain && p.stop_loss && (
                <p className="small plain">
                  If {marketName(p.symbol)} {p.side === "buy" ? "falls" : "rises"} to <Term k="stop_loss">{p.stop_loss}</Term> the trade
                  closes by itself; {p.take_profit ? <>at <Term k="take_profit">{p.take_profit}</Term> it takes the profit.</> : "there is no target."}
                </p>
              )}
              <div className="actions">
                <button className="btn btn-ghost" onClick={() => void act(`/v1/positions/${p.id}:breakeven?venue=${p.venue}`)}>
                  <ShieldCheck size={18} aria-hidden /> Stop to breakeven
                </button>
                <button className="btn btn-ghost" onClick={() => (setTighten(p), setNewStop(p.stop_loss ?? ""))}>
                  <Crosshair size={18} aria-hidden /> Tighten stop
                </button>
                <button className="btn btn-danger-outline" onClick={() => (setClosing(p), setCloseLots(p.lots))}>
                  <X size={18} aria-hidden /> Close
                </button>
              </div>
            </section>
          );
        })
      )}

      {debriefs.length > 0 && (
        <section className="stack-s" aria-label="Recent debriefs">
          <h2>What happened in your last trades</h2>
          {debriefs.map((d) => (
            <DebriefCard key={d.position_id} d={d} />
          ))}
        </section>
      )}

      {tighten && (
        <Dialog title="Tighten the stop" onClose={() => setTighten(null)}>
          <p>
            Move the stop of {tighten.side.toUpperCase()} {tighten.symbol} closer to the price ({tighten.price}). It can only move closer, never
            further away: that would raise your risk.
          </p>
          <label>
            New stop <Help text="For a buy, higher than the current stop and below the price. For a sell, lower than the current stop and above the price." />
            <input inputMode="decimal" value={newStop} onChange={(e) => setNewStop(e.target.value)} autoFocus />
          </label>
          <div className="actions">
            <button className="btn btn-primary" disabled={!(Number(newStop) > 0) || newStop === tighten.stop_loss}
              onClick={() => (setTighten(null), void act(`/v1/positions/${tighten.id}:stop?venue=${tighten.venue}`, { stop: newStop }))}>
              Move the stop
            </button>
            <button className="btn btn-ghost" onClick={() => setTighten(null)}>
              Cancel
            </button>
          </div>
        </Dialog>
      )}

      {closing && (
        <Dialog title="Close this trade?" onClose={() => setClosing(null)}>
          <p>
            Close {closing.side.toUpperCase()} {closing.symbol} at the market price. Current result:{" "}
            {money((positions ?? []).find((x) => x.id === closing.id)?.pnl ?? closing.pnl, closing.currency, true)}.
          </p>
          <label>
            Lots to close (all: {closing.lots}) <Help text="Close part of the trade and keep the rest open. The rest keeps its stop and target." />
            <input inputMode="decimal" value={closeLots} onChange={(e) => setCloseLots(e.target.value)} />
          </label>
          <div className="actions">
            <button
              className="btn btn-danger"
              disabled={!(Number(closeLots) > 0 && Number(closeLots) <= Number(closing.lots))}
              onClick={() => {
                const part = Number(closeLots) < Number(closing.lots) ? `&lots=${closeLots}` : "";
                setClosing(null);
                void act(`/v1/positions/${closing.id}:close?venue=${closing.venue}${part}`);
              }}
            >
              {Number(closeLots) < Number(closing.lots) ? `Close ${closeLots} lots` : "Yes, close it"}
            </button>
            <button className="btn btn-ghost" onClick={() => setClosing(null)} autoFocus>
              Keep it open
            </button>
          </div>
        </Dialog>
      )}
    </div>
  );
}

/** T30: one card per closed trade: plan vs reality, the stop, what the market did, one lesson. */
export function DebriefCard({ d }: { d: Debrief }) {
  return (
    <details className="card debrief">
      <summary>
        <strong className={Number(d.net) >= 0 ? "gain" : "loss"}>{d.headline}</strong>{" "}
        <span className="muted small">{d.venue === "paper" ? "Paper" : "Real"}</span>
      </summary>
      <p className="small">{d.plan_vs_reality}</p>
      <p className="small">{d.stop}</p>
      <p className="small">{d.market}</p>
      <LevelSnapshot s={d.snapshot} />
      <p className="note small">
        <strong>Lesson{d.lesson_title ? `: ${d.lesson_title}` : ""}.</strong> {d.lesson_text}
        {!d.lesson_title && d.lesson_id && <span className="muted"> ({lessonName(d.lesson_id)})</span>}
      </p>
    </details>
  );
}

function LevelSnapshot({ s }: { s: Debrief["snapshot"] }) {
  const pts = (["stop", "entry", "target", "exit"] as const).filter((k) => s[k] !== null && s[k] !== undefined).map((k) => [k, s[k] as number] as const);
  if (pts.length < 2) return null;
  const lo = Math.min(...pts.map((p) => p[1])), hi = Math.max(...pts.map((p) => p[1]));
  const W = 300, H = 70, y = (v: number) => H - 8 - ((v - lo) / (hi - lo || 1)) * (H - 16);
  return (
    <svg viewBox={`0 0 ${W} ${H}`} className="snapshot" role="img" aria-label={pts.map(([k, v]) => `${k} ${v}`).join(", ")}>
      {pts.map(([k, v]) => (
        <g key={k} className={`lvl lvl-${k}`}>
          <line x1={k === "exit" ? 150 : 0} x2={W} y1={y(v)} y2={y(v)} />
          <text x={4} y={y(v) - 2}>{k}</text>
        </g>
      ))}
    </svg>
  );
}
