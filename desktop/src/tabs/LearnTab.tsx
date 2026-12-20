import { BookOpen, CheckCircle2, FlaskConical, Lock, ShieldCheck } from "lucide-react";
import { useEffect, useState } from "react";
import { api, ApiError } from "../api";
import { pct } from "../format";
import { Markdown, useLearn } from "../learn";
import type { BacktestSummary, ChallengeRow, CoachReport, LessonFull, LessonSummary, QuizResult, StrategyInfo, ValidationSummary } from "../types";
import { GoalPlanner } from "./GoalPlanner";

const GRADE = { strong: "Strong evidence", moderate: "Some evidence", experimental: "Experimental" } as const;

/** T12: the strategy library, each with its plain-language card. Nothing here trades for real until validated. */
export function StrategyLibrary() {
  const [items, setItems] = useState<StrategyInfo[] | null>(null);
  useEffect(() => {
    api<StrategyInfo[]>("/v1/strategies").then(setItems, () => setItems([]));
  }, []);
  if (!items || items.length === 0) return null;
  return (
    <div className="card">
      <h2>Strategies the bot knows</h2>
      <p className="muted small">All run on paper until the validation lab has tested them on your markets.</p>
      <ul className="stack-s" aria-label="Strategy library">
        {items.map((s) => (
          <li key={s.id}>
            <details className="strategy">
              <summary>
                <strong>{s.name}</strong> <span className="muted small">{GRADE[s.grade]}{s.kind === "control" ? " · research control" : ""}</span>
              </summary>
              <div className="small"><Markdown text={s.description} /></div>
              <p className="small">
                <strong>What to expect:</strong> {s.expectation}
              </p>
              <pre className="catalog-card">{s.card.replace(/^# .*\n+/, "")}</pre>
              {s.kind !== "filter" && <BacktestBox strategy={s} />}
            </details>
          </li>
        ))}
      </ul>
    </div>
  );
}

export function LearnTab({ withTools = true }: { withTools?: boolean }) {
  const { glossary } = useLearn();
  const terms = Object.values(glossary).sort((x, y) => x.term.localeCompare(y.term));
  return (
    <div className="stack">
      <CoachCard />
      <LessonsPath />
      <Challenges />
      {withTools && <GoalPlanner />}
      {withTools && <StrategyLibrary />}
      {terms.length > 0 && (
        <div className="card">
          <h2>Words you'll see</h2>
          <dl className="glossary">
            {terms.map((t) => (
              <div key={t.key}>
                <dt>{t.term}</dt>
                <dd>{t.short}</dd>
              </div>
            ))}
          </dl>
        </div>
      )}
    </div>
  );
}

/** T30: the weekly coach report, with one focus for next week. */
function CoachCard() {
  const [r, setR] = useState<CoachReport | null>(null);
  useEffect(() => {
    api<CoachReport>("/v1/learn/coach").then(setR, () => setR(null));
  }, []);
  if (!r) return null;
  const lines = r.text.split("\n").filter((l) => l !== r.focus);
  return (
    <div className="card coach">
      <h2>Your week</h2>
      <ul className="reasons">{lines.map((l) => <li key={l}>{l}</li>)}</ul>
      <p className="note"><strong>Focus:</strong> {r.focus}{r.lesson_title ? ` Lesson: ${r.lesson_title}.` : ""}</p>
    </div>
  );
}

/** T30: ten short lessons that unlock in order (or early when your own trades point at one), each with a quiz. */
function LessonsPath() {
  const [items, setItems] = useState<LessonSummary[] | null>(null);
  const [openId, setOpenId] = useState<string | null>(null);
  const load = () => api<LessonSummary[]>("/v1/learn/lessons").then(setItems, () => setItems([]));
  useEffect(() => {
    void load();
  }, []);
  if (!items || items.length === 0) return null;
  const done = items.filter((x) => x.done).length;
  return (
    <div className="card">
      <h2>Lessons</h2>
      <p className="muted small">{done} of {items.length} done · 3 to 5 minutes each</p>
      <ol className="lessons" aria-label="Lessons">
        {items.map((x) => (
          <li key={x.id} className={x.unlocked ? "" : "locked"}>
            <button className="btn btn-ghost lesson-btn" disabled={!x.unlocked} onClick={() => setOpenId(openId === x.id ? null : x.id)}>
              {x.done ? <CheckCircle2 size={16} aria-label="done" /> : x.unlocked ? <BookOpen size={16} aria-hidden /> : <Lock size={16} aria-label="locked" />}{" "}
              {x.title} <span className="muted small">{x.minutes} min</span>
            </button>
            {x.suggested && <p className="small warn-card">Suggested for you: {x.suggested}</p>}
            {openId === x.id && <LessonView id={x.id} onPassed={() => void load()} />}
          </li>
        ))}
      </ol>
    </div>
  );
}

export function LessonView({ id, onPassed }: { id: string; onPassed: () => void }) {
  const [ls, setLs] = useState<LessonFull | null>(null);
  const [answers, setAnswers] = useState<number[]>([]);
  const [res, setRes] = useState<QuizResult | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    api<LessonFull>(`/v1/learn/lessons/${id}`).then(setLs, (e) => setError(e instanceof ApiError ? e.message : "Could not load the lesson"));
  }, [id]);
  if (error) return <p className="loss small">{error}</p>;
  if (!ls) return <p className="muted small">Loading…</p>;
  const submit = async () => {
    const r = await api<QuizResult>(`/v1/learn/lessons/${id}/quiz`, { method: "POST", body: { answers } });
    setRes(r);
    if (r.passed) onPassed();
  };
  return (
    <div className="lesson stack-s">
      <Markdown text={ls.body} />
      <p className="note small"><strong>Take away:</strong> {ls.takeaway}</p>
      <h3>Quick quiz</h3>
      {ls.quiz.map((q, i) => (
        <fieldset key={q.q} className="quiz">
          <legend>{q.q}</legend>
          {q.options.map((o, j) => (
            <label key={o} className="quiz-option">
              <input type="radio" name={`${id}-${i}`} checked={answers[i] === j} onChange={() => setAnswers((a) => Object.assign([...a], { [i]: j }))} /> {o}
            </label>
          ))}
          {res && <p className={`small ${res.results[i].correct ? "gain" : "loss"}`}>{res.results[i].correct ? "Right. " : "Not quite. "}{res.results[i].why}</p>}
        </fieldset>
      ))}
      <button className="btn" onClick={() => void submit()} disabled={answers.filter((a) => a !== undefined).length < ls.quiz.length}>
        Check my answers
      </button>
      {res && <p className={res.passed ? "gain" : "muted"}>{res.passed ? "Lesson done: the next one is open." : "Read it once more and try again."}</p>}
    </div>
  );
}

/** T30: paper-only practice challenges. No rewards: the point is the habit. */
function Challenges() {
  const [items, setItems] = useState<ChallengeRow[] | null>(null);
  useEffect(() => {
    api<ChallengeRow[]>("/v1/learn/challenges").then(setItems, () => setItems([]));
  }, []);
  if (!items || items.length === 0) return null;
  const start = async (id: string) => setItems(await api<ChallengeRow[]>(`/v1/learn/challenges/${id}:start`, { method: "POST" }));
  return (
    <div className="card">
      <h2>Practice challenges (paper only)</h2>
      <ul className="stack-s">
        {items.map((c) => (
          <li key={c.id}>
            <strong>{c.title}</strong> <span className="muted small">{c.rules}</span>
            {c.started ? (
              <div className="odds-track odds-good" role="meter" aria-label={`${c.title} progress`} aria-valuemin={0} aria-valuemax={c.goal} aria-valuenow={c.progress}>
                <div className="odds-fill" style={{ width: `${(c.progress / c.goal) * 100}%` }} />
              </div>
            ) : (
              <button className="btn btn-ghost" onClick={() => void start(c.id)}>Start</button>
            )}
            {c.started && <p className="muted small">{c.done ? "Done. Well practised." : `${c.progress} of ${c.goal}`}</p>}
          </li>
        ))}
      </ul>
    </div>
  );
}

const TF_ORDER = ["D1", "H4", "H1", "M30", "M15", "M5", "M1"];

/** T13: run the strategy over this account's history with honest costs and your risk rules. Nothing is traded. */
export function BacktestBox({ strategy }: { strategy: StrategyInfo }) {
  const tf = TF_ORDER.find((t) => strategy.timeframes.length === 0 || strategy.timeframes.includes(t)) ?? "D1";
  const [symbol, setSymbol] = useState("XAUUSD");
  const [busy, setBusy] = useState(false);
  const [res, setRes] = useState<BacktestSummary | null>(null);
  const [card, setCard] = useState<ValidationSummary | null>(null);
  const [checking, setChecking] = useState(false);
  const [error, setError] = useState("");
  const check = async () => {
    setChecking(true);
    setError("");
    try {
      setCard(await api<ValidationSummary>("/v1/validations", { method: "POST", body: { strategy: strategy.id, symbols: [symbol.trim()], timeframe: tf } }));
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "The check could not run");
    } finally {
      setChecking(false);
    }
  };
  const go = async () => {
    setBusy(true);
    setError("");
    try {
      setRes(await api<BacktestSummary>("/v1/backtests", { method: "POST", body: { strategy: strategy.id, symbols: [symbol.trim()], timeframe: tf } }));
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "The test could not run");
    } finally {
      setBusy(false);
    }
  };
  const m = res?.metrics;
  const beat = res?.benchmarks.random?.beaten_share;
  return (
    <div className="backtest">
      <div className="backtest-row">
        <input value={symbol} onChange={(e) => setSymbol(e.target.value)} aria-label="Market to test" />
        <button className="btn btn-ghost" onClick={go} disabled={busy || !symbol.trim()}>
          <FlaskConical size={16} aria-hidden /> {busy ? "Testing…" : `Test on ${tf} history`}
        </button>
        <button className="btn btn-ghost" onClick={check} disabled={checking || !symbol.trim()}>
          <ShieldCheck size={16} aria-hidden /> {checking ? "Checking… (a minute or two)" : "Check for approval"}
        </button>
      </div>
      {error && <p className="loss small">{error}</p>}
      {res && m && (
        <div className="stack-s">
          <p className={`verdict-line ${res.verdict.level}`}>{res.verdict.text}</p>
          <p className="small">
            {res.symbols.join(", ")} {res.start.slice(0, 10)} to {res.end.slice(0, 10)}: return {pct(m.total_return, 1)}, worst drop {pct(m.max_drawdown, 1)}, {m.trades ?? 0} trades, {pct(m.win_rate)} winners
            {m.cost_share !== null ? `, costs took ${pct(m.cost_share)} of the gross` : ""}
            {beat !== null && beat !== undefined ? `. Beat ${pct(beat)} of random-entry runs` : ""}.
          </p>
          <p className="muted small">Full report: {res.report}</p>
        </div>
      )}
      {card && <ReportCard card={card} />}
    </div>
  );
}

const STATUS_TEXT: Record<string, string> = {
  approved: "Approved: may trade live within your autonomy settings",
  paper: "Paper only for now: collecting paper-trading evidence",
  experimental: "Not approved: paper only",
  retired: "Retired",
};

/** T14: the strategy report card, green / amber / red per check, in plain words. */
export function ReportCard({ card }: { card: ValidationSummary }) {
  const n = card.numbers;
  return (
    <div className="report-card stack-s">
      <p className={`verdict-line ${card.verdict.level}`}>{STATUS_TEXT[card.status] ?? card.status}</p>
      <p className="small">{card.verdict.text}</p>
      <ul className="checklist">
        {card.items.map((i) => (
          <li key={i.key} className={`check ${i.level}`}>
            <span className="dot" aria-label={i.level} />
            <div>
              <b>{i.title}</b>
              {!i.blocks && <span className="muted"> (for information)</span>}
              <div className="small">{i.text}</div>
            </div>
          </li>
        ))}
      </ul>
      <p className="muted small">
        Out of sample: {pct(n.oos_return, 1)}, {n.trades ?? 0} trades, {n.trials ?? 0} trials on record. Full report: {card.report}
      </p>
    </div>
  );
}
