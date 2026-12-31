// T22 Ideas: what the tested strategy library sees now, each with the trade ticket breakdown.
import { EyeOff, FlaskConical, RefreshCw, Search } from "lucide-react";
import { useEffect, useState } from "react";
import { api, ApiError } from "../api";
import { Empty, ErrorNote } from "../components/bits";
import { marketName } from "../learn";
import type { BestData, Idea, IdeasData } from "../types";
import { EvidenceBadge, ProbabilityBand, TicketLines } from "./parts";

const SKIP_KEY = "tc.skipped-ideas";
const ideaKey = (i: Idea) => `${i.symbol}|${i.id}|${i.side}|${i.entry}`;

export function IdeaCard({ idea, onSimulate, onSkip }: { idea: Idea; onSimulate: (i: Idea) => void; onSkip: (i: Idea) => void }) {
  return (
    <article className="card stack-s idea" aria-label={`${idea.side} ${idea.symbol} idea`}>
      <div className="watch-top">
        <strong>
          <span className={idea.side === "buy" ? "gain" : "loss"}>{idea.side === "buy" ? "Buy" : "Sell"}</span> {idea.symbol}{" "}
          <span className="muted small">{marketName(idea.symbol)} · {idea.timeframe}</span>
        </strong>
        <EvidenceBadge grade={idea.grade} />
      </div>
      <div className="muted small">
        {idea.name} · {idea.status === "approved" ? "approved by the validation lab" : "paper only until the validation lab approves it"}
      </div>
      {idea.p_win ? <ProbabilityBand p={idea.p_win} /> : <p className="muted small">No probability yet: this strategy has no trained model or past trades to learn from.</p>}
      {idea.skipped && <p className="note note-warn small">{idea.skipped}</p>}
      <details>
        <summary>Why?</summary>
        <ul className="reasons">
          {idea.rationale.map((r) => (
            <li key={r}>{r}</li>
          ))}
        </ul>
        {idea.exit_plan && <p className="muted small">Exit: {idea.exit_plan}</p>}
      </details>
      <TicketLines t={idea.ticket} currency={idea.currency} />
      <div className="actions">
        <button className="btn btn-primary" onClick={() => onSimulate(idea)}>
          <FlaskConical size={18} aria-hidden /> Simulate
        </button>
        <button className="btn btn-ghost" onClick={() => onSkip(idea)}>
          <EyeOff size={18} aria-hidden /> Skip
        </button>
      </div>
      <p className="muted small">Simulate runs the Trade Planner with this idea's stop and target. You approve or paper-trade it from there.</p>
    </article>
  );
}

export function BestNow({ onSimulate }: { onSimulate: (i: Idea) => void }) {
  const [best, setBest] = useState<BestData | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const find = () => {
    setBusy(true);
    setError(null);
    setBest(null);
    api<BestData>("/v1/ideas/best")
      .then(setBest, (e) => setError(e instanceof ApiError ? e.message : "Could not check the markets"))
      .finally(() => setBusy(false));
  };
  const idea = best?.idea;
  return (
    <section className="card stack-s" aria-label="Best trade now">
      <div className="watch-top">
        <p className="muted small">Compares fresh setups on the 1-hour and daily charts. Advice only: it never places a trade.</p>
        <button className="btn btn-primary" onClick={find} disabled={busy}>
          <Search size={18} aria-hidden /> {busy ? "Checking…" : "Best trade now"}
        </button>
      </div>
      <div className="stack-s" aria-live="polite">
        {busy && <p className="muted small">Checking every market you follow. This can take a minute or two.</p>}
        {best && !idea && <p className="note">No trade now. No strategy has a fresh setup on your {best.markets} markets.</p>}
        {best && idea && (
          <>
            <p className={best.good ? "note" : "note note-warn"}>
              <strong>{best.good ? "Best setup now" : "No trade now"}</strong>
              {best.good ? ` out of ${best.setups} found. ` : `. The least bad of ${best.setups} setups found is below, for information. `}
              In our two-year test, picking trades in a similar way lost less than guessing but still lost money.
            </p>
            {best.warning && <p className="note note-warn">{best.warning}</p>}
            {idea.against.length > 0 && (
              <ul className="reasons" aria-label="Why not">
                {idea.against.map((x) => (
                  <li key={x}>{x}</li>
                ))}
              </ul>
            )}
            {idea.test && <p className="muted small">Past test: {idea.test}.</p>}
            {idea.cost_share !== null && <p className="muted small">Costs take {Math.round(idea.cost_share * 100)}% of the money at risk.</p>}
          </>
        )}
      </div>
      {error && <ErrorNote text={error} />}
      {idea && <IdeaCard idea={idea} onSimulate={onSimulate} onSkip={() => setBest(null)} />}
    </section>
  );
}

export function Ideas({ onSimulate }: { onSimulate: (i: Idea) => void }) {
  const [data, setData] = useState<IdeasData | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [skipped, setSkipped] = useState<string[]>(() => JSON.parse(sessionStorage.getItem(SKIP_KEY) ?? "[]"));
  const load = () => {
    setError(null);
    api<IdeasData>("/v1/ideas").then(setData, (e) => setError(e instanceof ApiError ? e.message : "Could not load ideas"));
  };
  useEffect(load, []);
  const skip = (i: Idea) => {
    const next = [...skipped, ideaKey(i)];
    setSkipped(next);
    sessionStorage.setItem(SKIP_KEY, JSON.stringify(next));
  };
  if (error) return <ErrorNote text={error} />;
  if (!data) return <Empty>Scanning your markets with the strategy library… (this takes a few seconds)</Empty>;
  const shown = data.ideas.filter((i) => !skipped.includes(ideaKey(i)));
  const live = shown.filter((i) => !i.skipped), weak = shown.filter((i) => i.skipped && !i.news);
  const paused = shown.filter((i) => i.skipped && i.news);
  return (
    <div className="stack">
      <div className="watch-top">
        <p className="muted small">
          Watching {data.markets} markets on the 1-hour chart. Ideas are never orders: each one is simulated before anything is sent.
        </p>
        <button className="btn btn-ghost" onClick={() => (setData(null), load())}>
          <RefreshCw size={16} aria-hidden /> Refresh
        </button>
      </div>
      <BestNow onSimulate={onSimulate} />
      {data.warning && <p className="note note-warn" role="status">{data.warning}</p>}
      {live.length === 0 ? (
        <Empty>
          No ideas yet. The app is watching {data.markets} markets. Ideas appear when a tested strategy finds a setup.
        </Empty>
      ) : (
        <div className="ideas-grid">
          {live.map((i) => (
            <IdeaCard key={ideaKey(i)} idea={i} onSimulate={onSimulate} onSkip={skip} />
          ))}
        </div>
      )}
      {paused.length > 0 && (
        <details className="card" open>
          <summary>
            {paused.length} idea{paused.length === 1 ? "" : "s"} paused for news
          </summary>
          <div className="ideas-grid">
            {paused.map((i) => (
              <IdeaCard key={ideaKey(i)} idea={i} onSimulate={onSimulate} onSkip={skip} />
            ))}
          </div>
        </details>
      )}
      {weak.length > 0 && (
        <details className="card">
          <summary>
            {weak.length} idea{weak.length === 1 ? "" : "s"} skipped by the odds check
          </summary>
          <div className="ideas-grid">
            {weak.map((i) => (
              <IdeaCard key={ideaKey(i)} idea={i} onSimulate={onSimulate} onSkip={skip} />
            ))}
          </div>
        </details>
      )}
    </div>
  );
}
