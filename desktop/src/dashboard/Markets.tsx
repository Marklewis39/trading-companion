// T22 Markets: the watchlist with trend arrows per timeframe and "Why is it moving?".
import { CalendarClock, ChartCandlestick, FlaskConical, Minus, TrendingDown, TrendingUp } from "lucide-react";
import { useEffect, useState } from "react";
import { api, ApiError } from "../api";
import { Empty, ErrorNote } from "../components/bits";
import { ago, until } from "../format";
import { marketName, Term } from "../learn";
import type { CalendarEvent, MarketDetail, MarketLayer, NewsHeadline, WatchRow } from "../types";

const LABEL: Record<string, string> = {
  trend_up: "uptrend",
  trend_down: "downtrend",
  range: "ranging",
  unclear: "unclear",
  chaotic: "choppy",
  no_data: "no data",
};

const clock = (iso: string) => new Date(iso).toLocaleString([], { weekday: "short", hour: "2-digit", minute: "2-digit" });
const hm = (iso: string) => new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });

export function Headlines({ items }: { items: NewsHeadline[] }) {
  return (
    <div>
      <h4>In the news</h4>
      <ul className="reasons headlines">
        {items.map((h) => (
          <li key={h.id}>
            <span className="muted small">
              <Term k="importance">{"●".repeat(h.importance)}{"○".repeat(5 - h.importance)}</Term> {h.sources.join(", ")} · <Term k="time">{ago(h.published)}</Term>
            </span>
            <br />
            {h.title}
            {h.typical_reaction.length > 0 && (
              <span className="muted small">
                {" "}
                (<Term k="typical_reaction">typical reaction</Term>: {h.typical_reaction.map((r) => `${r.asset} ${r.direction}`).join(", ")})
              </span>
            )}
          </li>
        ))}
      </ul>
      <p className="muted small">The typical reaction is how prices have usually moved after news like this. It is not a prediction.</p>
    </div>
  );
}

function EventRow({ e }: { e: CalendarEvent }) {
  return (
    <li className={e.impact === "high" ? "impact-high" : ""}>
      <strong>{clock(e.time_utc)}</strong> {e.currency} <Term k="news_event">{e.title}</Term>
      {e.impact === "high" && <span className="muted small"> · high impact</span>}
      {e.no_trade_from && e.no_trade_until && (
        <span className="muted small">
          {" "}
          · <Term k="no_trade_window">no new trades {hm(e.no_trade_from)}–{hm(e.no_trade_until)}</Term>
        </span>
      )}
    </li>
  );
}

const STRIP = 10;

export function EventStrip({ events }: { events: CalendarEvent[] }) {
  const key = (e: CalendarEvent, i: number) => `${e.time_utc}${e.currency}${e.title}${i}`;
  return (
    <div>
      <h3>
        <CalendarClock size={16} aria-hidden /> Next 7 days
      </h3>
      <ul className="reasons event-strip">
        {events.slice(0, STRIP).map((e, i) => <EventRow key={key(e, i)} e={e} />)}
      </ul>
      {events.length > STRIP && (
        <details>
          <summary className="small">Show all {events.length} events</summary>
          <ul className="reasons event-strip">
            {events.slice(STRIP).map((e, i) => <EventRow key={key(e, i + STRIP)} e={e} />)}
          </ul>
        </details>
      )}
    </div>
  );
}

function Arrow({ l }: { l: MarketLayer }) {
  const Icon = l.label === "trend_up" ? TrendingUp : l.label === "trend_down" ? TrendingDown : Minus;
  return (
    <div className={`tf trend-${l.label === "trend_up" ? "up" : l.label === "trend_down" ? "down" : "none"}`}>
      <Term k="timeframe">
        <strong>{l.timeframe}</strong>
      </Term>
      <Icon size={20} aria-hidden />
      <Term k="trend">{LABEL[l.label] ?? l.label}</Term>
      <span className="muted small">
        <Term k="volatility">{l.volatility} volatility</Term>
      </span>
    </div>
  );
}

/** The bot's reading of one market, without buttons: also shown beside a website by the browser extension (T24). */
export function MarketReading({ detail }: { detail: MarketDetail }) {
  return (
    <>
      <p>{detail.market}</p>
      {!detail.tradeable && <p className="note note-warn small">No clear direction on the higher timeframes: the bot does not look for trades here now.</p>}
      <div className="tfs" aria-label="Trend on each timeframe">
        {detail.layers.map((l) => (
          <Arrow key={l.timeframe} l={l} />
        ))}
      </div>
      <div>
        <h3>Why is it moving?</h3>
        <ul className="reasons">
          {detail.why.map((w) => (
            <li key={w}>{w}</li>
          ))}
        </ul>
        {detail.last_event && detail.last_event.actual !== null && (
          <p className="small">
            Last release: {detail.last_event.currency} {detail.last_event.title}:{" "}
            <Term k="release">
              {detail.last_event.actual}
              {detail.last_event.unit} actual
              {detail.last_event.forecast !== null && ` vs ${detail.last_event.forecast}${detail.last_event.unit} expected`}
            </Term>
          </p>
        )}
        {detail.shock && <p className="note note-warn small" role="status">{detail.shock.text}</p>}
        {detail.paused && <p className="note note-warn small">{detail.paused}</p>}
        {detail.headlines && detail.headlines.length > 0 && <Headlines items={detail.headlines} />}
      </div>
      {detail.upcoming && detail.upcoming.length > 0 && <EventStrip events={detail.upcoming} />}
      {detail.next_event && (
        <p className="small">
          <CalendarClock size={14} aria-hidden /> Next: {detail.next_event.currency} <Term k="news_event">{detail.next_event.title}</Term>{" "}
          <Term k="time">{until(detail.next_event.time_utc)}</Term>
        </p>
      )}
      {detail.levels.length > 0 && (
        <div>
          <h3>
            <Term k="support_resistance">Levels that matter</Term>
          </h3>
          <ul className="reasons">
            {detail.levels.map((l) => (
              <li key={l}>{l}</li>
            ))}
          </ul>
        </div>
      )}
    </>
  );
}

export function Markets({ rows, ticks, selected, onSelect, onChart, onPlan }: {
  rows: WatchRow[] | null; ticks: Record<string, string>; selected: string | null; onSelect: (s: string) => void;
  onChart: (s: string) => void; onPlan: (s: string) => void;
}) {
  const [detail, setDetail] = useState<MarketDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const sym = selected ?? rows?.[0]?.symbol ?? null;
  useEffect(() => {
    if (!sym) return;
    setDetail(null);
    setError(null);
    api<MarketDetail>(`/v1/markets/${encodeURIComponent(sym)}`).then(setDetail, (e) => setError(e instanceof ApiError ? e.message : "Could not read this market"));
  }, [sym]);
  if (!rows) return <Empty>Loading markets…</Empty>;
  if (rows.length === 0) return <Empty>Your markets have no price yet. They appear here when trading opens. To change them, open Settings → Setup.</Empty>;
  return (
    <div className="split">
      <ul className="market-list" aria-label="Markets">
        {rows.map((r) => (
          <li key={r.symbol}>
            <button className={`market-row ${r.symbol === sym ? "on" : ""}`} onClick={() => onSelect(r.symbol)} aria-current={r.symbol === sym}>
              <span>
                <strong>{r.symbol}</strong> <span className="muted small">{marketName(r.symbol)}</span>
              </span>
              <Term k="price" className="num">{ticks[r.symbol] ?? r.bid}</Term>
              {r.change_pct !== null && (
                <Term k="change" className={`num small ${r.change_pct >= 0 ? "gain" : "loss"}`}>
                  {r.change_pct >= 0 ? "+" : "−"}
                  {Math.abs(r.change_pct).toFixed(2)}% today
                </Term>
              )}
            </button>
          </li>
        ))}
      </ul>
      <section className="card stack" aria-label={sym ? `${sym} details` : "Market details"}>
        <ErrorNote text={error} />
        {!detail && !error && <Empty>Reading the market…</Empty>}
        {detail && (
          <>
            <div className="watch-top">
              <h2>
                {detail.symbol} <span className="muted small">{marketName(detail.symbol)}</span>
              </h2>
              <div className="actions">
                <button className="btn btn-ghost" onClick={() => onChart(detail.symbol)}>
                  <ChartCandlestick size={18} aria-hidden /> Chart
                </button>
                <button className="btn btn-primary" onClick={() => onPlan(detail.symbol)}>
                  <FlaskConical size={18} aria-hidden /> Plan a trade
                </button>
              </div>
            </div>
            <MarketReading detail={detail} />
          </>
        )}
      </section>
    </div>
  );
}
