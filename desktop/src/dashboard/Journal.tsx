// T22 Journal: closed trades with filters, the weekly review, a debrief, notes and a replay on the chart.
import { ChartCandlestick, FileSpreadsheet, Save } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { api, ApiError } from "../api";
import { Empty, ErrorNote } from "../components/bits";
import { money } from "../format";
import { Term } from "../learn";
import { DebriefCard } from "../tabs/TradesTab";
import type { Debrief, JournalTrade } from "../types";
import type { FocusLine, Replay } from "./ChartView";

type Result = "all" | "wins" | "losses";

export function Journal({ currency, onReplay }: { currency: string; onReplay: (symbol: string, lines: FocusLine[], title: string, replay: Replay) => void }) {
  const [days, setDays] = useState(30);
  const [data, setData] = useState<{ trades: JournalTrade[]; review: string } | null>(null);
  const [debriefs, setDebriefs] = useState<Debrief[]>([]);
  const [symbol, setSymbol] = useState("all");
  const [venue, setVenue] = useState("all");
  const [result, setResult] = useState<Result>("all");
  const [open, setOpen] = useState<string | null>(null);
  const [note, setNote] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const [exported, setExported] = useState<string | null>(null);

  const load = () => api<{ trades: JournalTrade[]; review: string }>(`/v1/journal?days=${days}`).then(setData, (e) => setError(e instanceof ApiError ? e.message : "Could not load the journal"));
  useEffect(() => {
    void load();
    api<Debrief[]>("/v1/journal/debriefs?limit=100").then(setDebriefs, () => setDebriefs([]));
  }, [days]);

  const trades = useMemo(() => {
    const t = [...(data?.trades ?? [])].reverse();
    return t.filter((x) => (symbol === "all" || x.symbol === symbol) && (venue === "all" || (x.tags.venue ?? "paper") === venue)
      && (result === "all" || (result === "wins" ? Number(x.net) > 0 : Number(x.net) <= 0)));
  }, [data, symbol, venue, result]);
  const symbols = [...new Set((data?.trades ?? []).map((t) => t.symbol))];
  const sel = trades.find((t) => t.position_id === open) ?? null;

  const saveNote = async () => {
    if (!sel) return;
    try {
      await api(`/v1/journal/notes/${encodeURIComponent(sel.position_id)}`, { method: "PUT", body: { text: note } });
      setSaved(true);
      void load();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not save the note");
    }
  };

  const exportTrades = async () => {
    try {
      const r = await api<{ trades: number; path: string }>("/v1/journal/export", { method: "POST" });
      setExported(`Saved ${r.trades} trade${r.trades === 1 ? "" : "s"} to ${r.path}`);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not save the spreadsheet");
    }
  };

  return (
    <div className="stack">
      <ErrorNote text={error} />
      <div className="filters">
        <button className="btn btn-ghost" onClick={() => void exportTrades()}>
          <FileSpreadsheet size={16} aria-hidden /> Save all trades as a spreadsheet
        </button>
        {exported && <p role="status">{exported}</p>}
      </div>
      {data?.review && (
        <section className="card stack-s" aria-label="Weekly review">
          <h2>Review</h2>
          <ul className="reasons">
            {data.review.split("\n").map((l) => (
              <li key={l}>{l}</li>
            ))}
          </ul>
        </section>
      )}
      <section className="card stack-s" aria-label="Closed trades">
        <div className="filters" role="group" aria-label="Filters">
          <label className="inline">
            Period
            <select value={days} onChange={(e) => setDays(Number(e.target.value))}>
              {[7, 30, 90, 365].map((d) => (
                <option key={d} value={d}>
                  Last {d} days
                </option>
              ))}
            </select>
          </label>
          <label className="inline">
            Market
            <select value={symbol} onChange={(e) => setSymbol(e.target.value)}>
              <option value="all">All</option>
              {symbols.map((s) => (
                <option key={s}>{s}</option>
              ))}
            </select>
          </label>
          <label className="inline">
            Account
            <select value={venue} onChange={(e) => setVenue(e.target.value)}>
              <option value="all">All</option>
              <option value="paper">Paper</option>
              <option value="live">Real</option>
            </select>
          </label>
          <label className="inline">
            Result
            <select value={result} onChange={(e) => setResult(e.target.value as Result)}>
              <option value="all">All</option>
              <option value="wins">Winners</option>
              <option value="losses">Losers</option>
            </select>
          </label>
        </div>
        {!data ? (
          <Empty>Loading the journal…</Empty>
        ) : trades.length === 0 ? (
          <Empty>No closed trades in this period. Paper trades count too: plan one in the Planner.</Empty>
        ) : (
          <table className="table">
            <thead>
              <tr>
                <th>Closed</th>
                <th>Market</th>
                <th>Side</th>
                <th>Size</th>
                <th>Entry</th>
                <th>Exit</th>
                <th>Result (R)</th>
                <th>Net</th>
                <th>Account</th>
              </tr>
            </thead>
            <tbody>
              {trades.map((t) => (
                <tr key={t.position_id} className={t.position_id === open ? "on" : ""} onClick={() => (setOpen(t.position_id), setNote(t.note ?? ""), setSaved(false))}
                  tabIndex={0} onKeyDown={(e) => e.key === "Enter" && (setOpen(t.position_id), setNote(t.note ?? ""), setSaved(false))}>
                  <td>{new Date(t.closed_at).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" })}</td>
                  <td>{t.symbol}</td>
                  <td className={t.side === "buy" ? "gain" : "loss"}>{t.side === "buy" ? "Buy" : "Sell"}</td>
                  <td><Term k="lots">{t.lots} lots</Term></td>
                  <td><Term k="entry">{t.entry}</Term></td>
                  <td><Term k="price">{t.exit}</Term></td>
                  <td><Term k="r_multiple">{t.realised_r === null ? "—" : `${Number(t.realised_r) >= 0 ? "+" : ""}${Number(t.realised_r).toFixed(2)}R`}</Term></td>
                  <td className={Number(t.net) >= 0 ? "gain" : "loss"}><Term k="net_result">{money(t.net, currency, true)}</Term></td>
                  <td>{(t.tags.venue ?? "paper") === "paper" ? "Paper" : "Real"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
      {sel && (
        <section className="card stack-s" aria-label="Trade details">
          <div className="watch-top">
            <h2>
              {sel.side === "buy" ? "Buy" : "Sell"} {sel.symbol} · {sel.strategy === "manual" ? "your own trade" : sel.strategy}
            </h2>
            <button className="btn btn-ghost" onClick={() => onReplay(sel.symbol, [
              { price: Number(sel.entry), label: "entry", kind: "entry" },
              ...(sel.planned_stop ? [{ price: Number(sel.planned_stop), label: "stop", kind: "stop" as const }] : []),
              ...(sel.planned_target ? [{ price: Number(sel.planned_target), label: "target", kind: "target" as const }] : []),
              { price: Number(sel.exit), label: "exit", kind: "exit" },
            ], `Replay: ${sel.side} ${sel.symbol}, opened ${new Date(sel.opened_at).toLocaleString()} and closed ${new Date(sel.closed_at).toLocaleString()}.`,
              { opened: Date.parse(sel.opened_at) / 1000, closed: Date.parse(sel.closed_at) / 1000, side: sel.side })}>
              <ChartCandlestick size={18} aria-hidden /> Replay on the chart
            </button>
          </div>
          {debriefs.find((d) => d.position_id === sel.position_id) ? (
            <DebriefCard d={debriefs.find((d) => d.position_id === sel.position_id)!} />
          ) : (
            <p className="muted small">No debrief for this trade (trades closed before learn mode have none).</p>
          )}
          <label>
            Your note (what you saw, how you felt, what you would do differently)
            <textarea value={note} maxLength={2000} rows={3} onChange={(e) => (setNote(e.target.value), setSaved(false))} />
          </label>
          <div className="actions">
            <button className="btn" onClick={() => void saveNote()}>
              <Save size={16} aria-hidden /> Save note
            </button>
            {saved && <span className="muted small" role="status">Saved.</span>}
          </div>
        </section>
      )}
    </div>
  );
}
