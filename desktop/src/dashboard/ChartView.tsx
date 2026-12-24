// T22 Chart: candles (TradingView Lightweight Charts) with toggleable overlays and "Explain this chart".
import { CandlestickSeries, createChart, createSeriesMarkers, LineSeries, LineStyle, type IChartApi, type ISeriesApi, type LogicalRange, type UTCTimestamp } from "lightweight-charts";
import { useEffect, useRef, useState } from "react";
import { api, ApiError } from "../api";
import { Empty, ErrorNote } from "../components/bits";
import { marketName, Term } from "../learn";
import type { ChartBar, ChartData } from "../types";

const TFS = ["M1", "M5", "M15", "H1", "H4", "D1"] as const;
const TF_WORDS: Record<(typeof TFS)[number], string> = { M1: "1 minute", M5: "5 minutes", M15: "15 minutes", H1: "1 hour", H4: "4 hours", D1: "1 day" };
const TF_SECONDS: Record<string, number> = { M1: 60, M5: 300, M15: 900, H1: 3600, H4: 14400, D1: 86400 };
type Layer = "zones" | "gaps" | "structure" | "averages" | "ideas";
const LAYERS: { id: Layer; label: string }[] = [
  { id: "zones", label: "Support & resistance" },
  { id: "gaps", label: "Gaps & order blocks" },
  { id: "structure", label: "Structure labels" },
  { id: "averages", label: "Moving averages 50/200" },
  { id: "ideas", label: "Strategy ideas" },
];

/** Prices to draw as lines, e.g. a past trade replayed from the journal. */
export interface FocusLine {
  price: number;
  label: string;
  kind: "entry" | "stop" | "target" | "exit";
}

/** A closed trade shown at the time it happened. Times in seconds. */
export interface Replay {
  opened: number;
  closed: number;
  side: "buy" | "sell";
}

const AFTER = 40; // candles shown after the exit

/** The smallest timeframe that still leaves room around the whole trade in 300 candles. */
export function replayTimeframe(r: Replay): (typeof TFS)[number] {
  return (["M15", "H1", "H4"] as const).find((t) => (r.closed - r.opened) / TF_SECONDS[t] <= 150) ?? "D1";
}

/** The candle a moment belongs to; null when it is outside the loaded candles. */
export function candleAt(bars: ChartBar[], time: number, seconds: number): number | null {
  const b = [...bars].reverse().find((x) => x.time <= time);
  // a weekend or a gap can sit between two candles, but not after the last one
  return b && (b !== bars[bars.length - 1] || time < b.time + seconds) ? b.time : null;
}

/** Newest live price; ``at`` is the broker's own time in seconds. */
export interface LiveTick {
  bid: number;
  at: number;
}

/** The candle being drawn after one more price. A price past the candle's end starts a new one. */
export function addTick(last: ChartBar, tick: LiveTick, seconds: number): ChartBar {
  if (tick.at < last.time) return last; // older than this candle
  const n = Math.floor((tick.at - last.time) / seconds);
  if (n > 0) return { time: last.time + n * seconds, open: tick.bid, high: tick.bid, low: tick.bid, close: tick.bid };
  return { ...last, high: Math.max(last.high, tick.bid), low: Math.min(last.low, tick.bid), close: tick.bid };
}

const SR = /support|resistance|prior_|round|pivot/;
const isGap = (k: string) => /fvg|order_block|flip/.test(k);

function cssVar(name: string): string {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim() || "#888";
}

interface Rect {
  x: number;
  y: number;
  w: number;
  h: number;
  kind: string;
  text: string;
}

export function ChartView({ symbols, symbol, onSymbol, focus, title, tick: live, replay }: {
  symbols: string[]; symbol: string; onSymbol: (s: string) => void; focus?: FocusLine[]; title?: string; tick?: LiveTick; replay?: Replay;
}) {
  const [tf, setTf] = useState<(typeof TFS)[number]>(() => (replay ? replayTimeframe(replay) : "H1"));
  const tick = replay ? undefined : live; // today's price does not belong on an old chart
  const until = replay ? new Date((replay.closed + AFTER * TF_SECONDS[tf]) * 1000).toISOString() : null;
  const [data, setData] = useState<ChartData | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [show, setShow] = useState<Record<Layer, boolean>>(() => ({ zones: true, gaps: true, structure: false, averages: true, ideas: true, ...JSON.parse(localStorage.getItem("tc.layers") ?? "{}") }));
  const [rects, setRects] = useState<Rect[]>([]);
  const box = useRef<HTMLDivElement>(null);
  const candles = useRef<ISeriesApi<"Candlestick"> | null>(null);
  const bar = useRef<ChartBar | null>(null); // the candle being drawn
  const view = useRef<{ key: string; range: LogicalRange | null }>({ key: "", range: null }); // kept when new candles load
  const rollTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const [closed, setClosed] = useState(0); // goes up when a candle closes: read the chart again

  useEffect(() => {
    setData(null);
    setError(null);
  }, [symbol, tf, until]);

  useEffect(() => {
    let on = true;
    api<ChartData>(`/v1/chart/${encodeURIComponent(symbol)}?timeframe=${tf}&count=300${until ? `&until=${encodeURIComponent(until)}` : ""}`).then((d) => on && setData(d),
      (e) => on && setError(e instanceof ApiError ? e.message : "Could not load the chart"));
    return () => void (on = false);
  }, [symbol, tf, until, closed]);

  // live prices draw the newest candle; once it closes, the closed chart is read again for the analysis
  const bid = tick?.bid, at = tick?.at;
  useEffect(() => {
    if (!data || data.timeframe !== tf || !bar.current || !candles.current || bid === undefined || at === undefined) return;
    const next = addTick(bar.current, { bid, at }, TF_SECONDS[tf]);
    if (next === bar.current) return;
    const rolled = next.time > bar.current.time;
    bar.current = next;
    candles.current.update({ time: next.time as UTCTimestamp, open: next.open, high: next.high, low: next.low, close: next.close });
    if (rolled) rollTimer.current = setTimeout(() => setClosed((n) => n + 1), 3000); // the core waits 2 s for a candle's last ticks
  }, [bid, at, data, tf]);
  useEffect(() => () => clearTimeout(rollTimer.current), [symbol, tf]);

  useEffect(() => localStorage.setItem("tc.layers", JSON.stringify(show)), [show]);

  useEffect(() => {
    const el = box.current;
    if (!el || !data || data.bars.length === 0) return;
    const text = cssVar("--muted"), line = cssVar("--line"), gain = cssVar("--gain"), loss = cssVar("--loss");
    const chart: IChartApi = createChart(el, {
      autoSize: true,
      layout: { background: { color: "transparent" }, textColor: text, fontFamily: "Inter, Segoe UI, system-ui, sans-serif", attributionLogo: true },
      grid: { vertLines: { color: line }, horzLines: { color: line } },
      rightPriceScale: { borderColor: line },
      timeScale: { borderColor: line, timeVisible: true, secondsVisible: false },
    });
    const minMove = 10 ** -data.digits;
    const series: ISeriesApi<"Candlestick"> = chart.addSeries(CandlestickSeries, {
      upColor: gain, downColor: loss, wickUpColor: gain, wickDownColor: loss, borderVisible: false,
      priceFormat: { type: "price", precision: data.digits, minMove },
    });
    candles.current = series;
    bar.current = data.bars[data.bars.length - 1];
    series.setData(data.bars.map((b) => ({ time: b.time as UTCTimestamp, open: b.open, high: b.high, low: b.low, close: b.close })));
    if (show.averages) {
      const a = chart.addSeries(LineSeries, { color: cssVar("--info"), lineWidth: 2, priceLineVisible: false, lastValueVisible: false, title: "MA 50" });
      a.setData(data.ema50.map((p) => ({ time: p.time as UTCTimestamp, value: p.value })));
      const b = chart.addSeries(LineSeries, { color: cssVar("--warn"), lineWidth: 2, priceLineVisible: false, lastValueVisible: false, title: "MA 200" });
      b.setData(data.ema200.map((p) => ({ time: p.time as UTCTimestamp, value: p.value })));
    }
    const trade = (["opened", "closed"] as const).flatMap((k) => {
      const time = replay ? candleAt(data.bars, replay[k], TF_SECONDS[data.timeframe]) : null;
      const up = (replay?.side === "buy") === (k === "opened"); // buying: arrow up from below; selling: arrow down from above
      return time === null ? [] : [{ time: time as UTCTimestamp, position: up ? ("belowBar" as const) : ("aboveBar" as const), shape: up ? ("arrowUp" as const) : ("arrowDown" as const),
        color: cssVar("--accent"), text: k === "opened" ? "Entry" : "Exit" }];
    });
    const marks = [
      ...trade,
      ...(show.ideas ? data.markers.map((m) => ({ time: m.time as UTCTimestamp, position: m.side === "buy" ? ("belowBar" as const) : ("aboveBar" as const),
        shape: m.side === "buy" ? ("arrowUp" as const) : ("arrowDown" as const), color: m.side === "buy" ? gain : loss, text: `${m.side === "buy" ? "Buy" : "Sell"}: ${m.name}` })) : []),
      ...(show.structure ? data.overlays.labels.filter((l) => /bos|choch|HH|HL|LH|LL|sweep/i.test(l.kind)).map((l) => ({ time: l.time as UTCTimestamp,
        position: l.direction >= 0 ? ("belowBar" as const) : ("aboveBar" as const), shape: "circle" as const, color: text, text: l.kind.toUpperCase().replace("_", " ") })) : []),
    ].sort((x, y) => x.time - y.time);
    createSeriesMarkers(series, marks);
    if (show.structure) {
      for (const l of data.overlays.lines) series.createPriceLine({ price: l.price, color: text, lineStyle: LineStyle.Dotted, lineWidth: 1, title: l.kind.replace("_", " "), axisLabelVisible: false });
    }
    if (show.ideas) {
      const last = [...data.markers].reverse().find((m) => !m.skipped);
      if (last?.stop != null) series.createPriceLine({ price: last.stop, color: loss, lineStyle: LineStyle.Dashed, lineWidth: 1, title: "idea stop" });
      if (last?.targets[0] != null) series.createPriceLine({ price: last.targets[0], color: gain, lineStyle: LineStyle.Dashed, lineWidth: 1, title: "idea target" });
    }
    for (const f of focus ?? []) {
      series.createPriceLine({ price: f.price, title: f.label, lineWidth: 2, lineStyle: f.kind === "exit" ? LineStyle.Solid : LineStyle.Dashed,
        color: f.kind === "stop" ? loss : f.kind === "target" ? gain : f.kind === "exit" ? cssVar("--accent") : text });
    }
    const key = `${data.symbol} ${data.timeframe} ${until ?? ""}`;
    if (view.current.key === key && view.current.range) chart.timeScale().setVisibleLogicalRange(view.current.range);
    else chart.timeScale().fitContent();

    // zone boxes: an SVG layer under the price scale, redrawn when the view moves or resizes
    const draw = () => {
      const scale = chart.priceScale("right").width();
      const w = el.clientWidth - scale;
      const out: Rect[] = [];
      for (const b of data.overlays.boxes) {
        const sr = SR.test(b.kind), gap = isGap(b.kind);
        if ((sr && !show.zones) || (gap && !show.gaps) || (!sr && !gap)) continue;
        const y1 = series.priceToCoordinate(b.to), y2 = series.priceToCoordinate(b.from);
        if (y1 === null || y2 === null) continue;
        const x0 = chart.timeScale().timeToCoordinate(b.start as UTCTimestamp) ?? 0;
        out.push({ x: Math.max(0, x0), y: Math.min(y1, y2), w: Math.max(0, w - Math.max(0, x0)), h: Math.max(2, Math.abs(y2 - y1)), kind: gap ? "gap" : b.kind.includes("resistance") || b.kind.includes("high") ? "res" : "sup", text: b.text });
      }
      setRects(out);
    };
    const ts = chart.timeScale();
    ts.subscribeVisibleLogicalRangeChange(draw);
    let lastW = el.clientWidth;
    const ro = typeof ResizeObserver !== "undefined" ? new ResizeObserver(() => requestAnimationFrame(() => {
      if (Math.abs(el.clientWidth - lastW) > 40) ts.fitContent(); // window resized: show the whole range again
      lastW = el.clientWidth;
      draw();
    })) : null;
    ro?.observe(el);
    requestAnimationFrame(draw);
    return () => {
      ts.unsubscribeVisibleLogicalRangeChange(draw);
      ro?.disconnect();
      view.current = { key, range: ts.getVisibleLogicalRange() };
      candles.current = null;
      chart.remove();
    };
  }, [data, show, focus, replay, until]);

  return (
    <div className="chart-screen">
      <div className="chart-main card stack-s">
        <div className="chart-tools">
          <label className="inline">
            Market
            <select value={symbol} onChange={(e) => onSymbol(e.target.value)}>
              {[...new Set([symbol, ...symbols])].map((s) => (
                <option key={s} value={s}>
                  {s} ({marketName(s)})
                </option>
              ))}
            </select>
          </label>
          <div className="seg" role="group" aria-label="Timeframe">
            {TFS.map((t) => (
              <button key={t} className={`btn ${t === tf ? "btn-primary" : "btn-ghost"}`} aria-pressed={t === tf} onClick={() => setTf(t)}>
                {t}
              </button>
            ))}
          </div>
          <span className="muted small">
            Each candle: <Term k="timeframe">{TF_WORDS[tf]}</Term>
          </span>
          {tick && (
            <span className="muted small">
              Last price: <Term k="last_tick" className="num">{new Date(tick.at * 1000).toLocaleTimeString()}</Term>
            </span>
          )}
        </div>
        <div className="layers" role="group" aria-label="Overlays">
          {LAYERS.map((l) => (
            <label key={l.id} className="check">
              <input type="checkbox" checked={show[l.id]} onChange={(e) => setShow({ ...show, [l.id]: e.target.checked })} /> {l.label}
            </label>
          ))}
        </div>
        {title && <p className="note small">{title}</p>}
        <ErrorNote text={error} />
        <div className="chart-box" aria-label={`${symbol} ${tf} chart`} role="img">
          <div ref={box} className="chart-canvas" />
          <svg className="chart-overlay" aria-hidden>
            {rects.map((r, i) => (
              <rect key={i} x={r.x} y={r.y} width={r.w} height={r.h} className={`zone zone-${r.kind}`}>
                <title>{r.text}</title>
              </rect>
            ))}
          </svg>
          {!data && !error && <div className="chart-loading muted">Loading the chart…</div>}
        </div>
      </div>
      <aside className="card stack-s chart-explain" aria-label="Explain this chart">
        <h2>Explain this chart</h2>
        {!data ? (
          <Empty>Reading the chart…</Empty>
        ) : (
          <>
            <p>{data.explain.market}</p>
            {!data.explain.tradeable && <p className="note note-warn small">No clear direction on the higher timeframes: the bot stays out.</p>}
            <h3>What the chart shows</h3>
            <ul className="reasons">
              {[...data.explain.levels, ...data.explain.chart].map((l) => (
                <li key={l}>{l}</li>
              ))}
            </ul>
            <h3>Strategy ideas</h3>
            {data.markers.length === 0 ? (
              <p className="muted small">No tested strategy has a setup on this chart right now.</p>
            ) : (
              <ul className="reasons">
                {data.markers.slice(-5).map((m) => (
                  <li key={`${m.time}${m.name}`}>
                    <strong className={m.side === "buy" ? "gain" : "loss"}>{m.side === "buy" ? "Buy" : "Sell"}</strong> · {m.name}: {m.text}
                    {m.skipped && <span className="muted"> (skipped: {m.skipped})</span>}
                  </li>
                ))}
              </ul>
            )}
            <p className="muted small">Shaded boxes: green-edged support, red-edged resistance, blue gaps and order blocks. Hover a box for what it is.</p>
          </>
        )}
      </aside>
    </div>
  );
}
