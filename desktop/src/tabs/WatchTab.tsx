import { ArrowDownRight, ArrowRight, ArrowUpRight, CalendarClock } from "lucide-react";
import { Empty } from "../components/bits";
import { until } from "../format";
import { Term } from "../learn";
import type { WatchRow } from "../types";

const TREND = {
  up: { icon: ArrowUpRight, text: "Uptrend", cls: "gain" },
  down: { icon: ArrowDownRight, text: "Downtrend", cls: "loss" },
  none: { icon: ArrowRight, text: "No clear trend", cls: "muted" },
} as const;

export function WatchTab({ rows, ticks, onPlan }: { rows: WatchRow[] | null; ticks: Record<string, string>; onPlan: (symbol: string) => void }) {
  if (rows === null) return <Empty>Loading markets…</Empty>;
  if (rows.length === 0) return <Empty>Your markets have no price yet. They appear here when trading opens.</Empty>;
  return (
    <ul className="stack-s" aria-label="Watchlist">
      {rows.map((r) => {
        const t = TREND[r.trend];
        const Icon = t.icon;
        return (
          <li key={r.symbol}>
            <button className="card watch" onClick={() => onPlan(r.symbol)} aria-label={`Plan a trade on ${r.symbol}`}>
              <div className="watch-top">
                <strong>{r.symbol}</strong>
                <Term k="price" className="num">{ticks[r.symbol] ?? r.bid}</Term>
              </div>
              <div className="watch-bottom">
                <span className={`chip ${t.cls}`}>
                  <Icon size={16} aria-hidden /> {t.text} (daily)
                </span>
                {r.change_pct !== null && (
                  <Term k="change" className={`num small ${r.change_pct >= 0 ? "gain" : "loss"}`}>
                    {r.change_pct >= 0 ? "+" : "−"}
                    {Math.abs(r.change_pct).toFixed(2)}% today
                  </Term>
                )}
              </div>
              {r.market && <div className={`small market ${r.tradeable === false ? "muted" : ""}`}>{r.market}</div>}
              {r.next_event && (
                <div className="muted small">
                  <CalendarClock size={14} aria-hidden /> <Term k="news_event">{r.next_event.title}</Term>{" "}
                  <Term k="time">{until(r.next_event.time_utc)}</Term>
                  {r.next_event.impact === "high" && <span className="chip warn small">high impact</span>}
                </div>
              )}
            </button>
          </li>
        );
      })}
    </ul>
  );
}
