// T22 Home: account cards, mode, market mood, upcoming news.
import { CalendarClock, Minus, TrendingDown, TrendingUp } from "lucide-react";
import { useEffect, useState } from "react";
import { api } from "../api";
import { Empty } from "../components/bits";
import { MODE_LABEL, money, pct, when } from "../format";
import { marketName, Term } from "../learn";
import type { CalendarEvent, HomeData, WatchRow } from "../types";
import { RiskRing, Stat } from "./parts";

const MODE_TEXT: Record<string, string> = {
  paper: "Practice only: trades go to the pretend account.",
  suggest: "The bot shows ideas and never sends anything.",
  approve: "The bot sends a trade only after you press Approve.",
  auto: "The bot trades by itself within your limits.",
};

export function Home({ home, watch, onMarket }: { home: HomeData | null; watch: WatchRow[] | null; onMarket: (s: string) => void }) {
  const [events, setEvents] = useState<CalendarEvent[] | null>(null);
  useEffect(() => {
    api<CalendarEvent[]>("/v1/calendar?hours=48").then(setEvents, () => setEvents([]));
  }, []);
  return (
    <div className="dash-grid">
      <section className="card stack-s span-2" aria-label="Accounts">
        <h2>Accounts</h2>
        {!home ? (
          <Empty>Loading accounts…</Empty>
        ) : (
          <div className="accounts">
            {home.accounts.map((a) => {
              const today = Number(a.today_pnl);
              return (
                <div key={a.venue} className="account">
                  <div className="watch-top">
                    <strong>{a.venue === "paper" ? "Paper account" : "Platform account"}</strong>
                    <span className="muted small">{a.open_positions === 1 ? "1 open trade" : `${a.open_positions} open trades`}</span>
                  </div>
                  <div className="account-row">
                    <Stat label="Balance" term="balance">{money(a.balance, a.currency)}</Stat>
                    <Stat label="Equity" term="equity">{money(a.equity, a.currency)}</Stat>
                    <Stat label="Today" term="daily_result" sub={a.today_pct === null ? undefined : <Term k="risk_pct">{pct(a.today_pct, 2)} of the day's start</Term>}>
                      <span className={today > 0 ? "gain" : today < 0 ? "loss" : ""}>{money(a.today_pnl, a.currency, true)}</span>
                    </Stat>
                    <div className="stat ring-stat">
                      <Term k="loss_limit">
                        <RiskRing used={a.loss_used} label={`${pct(a.loss_used)} of today's loss limit used`} />
                      </Term>
                      <div className="muted small">
                        of today's loss limit used (<Term k="loss_limit">{money(a.loss_limit, a.currency)} = {pct(a.loss_limit_pct, 1)}</Term>)
                      </div>
                    </div>
                  </div>
                  {a.recovery && <p className="note small">{a.recovery.text}</p>}
                </div>
              );
            })}
          </div>
        )}
      </section>

      <section className="card stack-s" aria-label="Mode">
        <h2>Mode</h2>
        {home && (
          <>
            <span className={`badge mode-${home.mode}`}>{MODE_LABEL[home.mode] ?? home.mode}</span>
            <p className="small">{MODE_TEXT[home.mode]}</p>
            <p className="muted small">
              Risk per trade: <Term k="risk_pct">{pct(home.risk_per_trade, 2)} of the account</Term>. Change it in Settings.
            </p>
            {home.kill_switch && <p className="note note-bad small">The kill switch is on: no new trades until you review and reset it.</p>}
          </>
        )}
      </section>

      <section className="card stack-s span-3" aria-label="Market mood">
        <h2>Market mood</h2>
        {!watch ? (
          <Empty>Loading markets…</Empty>
        ) : watch.length === 0 ? (
          <Empty>No markets yet. Add some in Settings → Setup.</Empty>
        ) : (
          <div className="mood">
            {watch.map((w) => {
              const Icon = w.trend === "up" ? TrendingUp : w.trend === "down" ? TrendingDown : Minus;
              const word = w.tradeable === false ? "choppy, no clear direction" : w.trend === "up" ? "uptrend" : w.trend === "down" ? "downtrend" : "ranging";
              return (
                <button key={w.symbol} className={`mood-chip trend-${w.trend}`} onClick={() => onMarket(w.symbol)}>
                  <Icon size={16} aria-hidden /> <strong>{marketName(w.symbol)}</strong>: <Term k="trend">{word}</Term>
                </button>
              );
            })}
          </div>
        )}
      </section>

      <section className="card stack-s span-3" aria-label="Upcoming news">
        <h2>News in the next 48 hours</h2>
        {events === null ? (
          <Empty>Loading the calendar…</Empty>
        ) : events.length === 0 ? (
          <Empty>No medium or high impact news for your markets in the next 48 hours (or no calendar is connected).</Empty>
        ) : (
          <ul className="events">
            {events.map((e, i) => (
              <li key={`${e.time_utc}${e.currency}${e.title}${i}`}>
                <span className={`badge impact-${e.impact}`}>{e.impact === "high" ? "High impact" : "Medium impact"}</span>{" "}
                <CalendarClock size={14} aria-hidden /> <Term k="time">{when(e.time_utc)}</Term> · {e.currency}{" "}
                <Term k="news_event">{e.title}</Term>
                {e.surprise_text && <div className="muted small">{e.surprise_text}</div>}
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}
