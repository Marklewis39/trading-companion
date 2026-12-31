// T22: the full dashboard. Kill switch on every screen, every number with a glossary term, ideas → planner,
// the trade ticket order, the chart and colour contrast (WCAG AA) of the design tokens in both themes.
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { candleAt, ChartView, replayTimeframe } from "./dashboard/ChartView";
import { Dashboard, SCREENS } from "./dashboard/Dashboard";
import { Home } from "./dashboard/Home";
import { BestNow, IdeaCard } from "./dashboard/Ideas";
import { Journal } from "./dashboard/Journal";
import { Markets } from "./dashboard/Markets";
import { LearnProvider } from "./learn";
import { mockFetch, uncovered } from "./test-utils";
import type { CalendarEvent, HomeData, Idea, JournalTrade, MarketDetail, WatchRow } from "./types";

// the chart library draws on a canvas, which jsdom does not have: record what the screen asks it to draw
const drawn = vi.hoisted(() => ({ series: [] as string[], lines: [] as string[], markers: 0, updates: [] as number[] }));
vi.mock("lightweight-charts", () => {
  const series = (kind: string) => {
    drawn.series.push(kind);
    return { setData: () => {}, update: (b: { close: number }) => drawn.updates.push(b.close), createPriceLine: (o: { title: string }) => drawn.lines.push(o.title), priceToCoordinate: (p: number) => p / 10 };
  };
  return {
    CandlestickSeries: "candles", LineSeries: "line", LineStyle: { Solid: 0, Dotted: 1, Dashed: 2 },
    createSeriesMarkers: (_s: unknown, m: unknown[]) => (drawn.markers = m.length),
    createChart: () => ({
      addSeries: (k: string) => series(k), remove: () => {}, priceScale: () => ({ width: () => 60 }),
      timeScale: () => ({ fitContent: () => {}, setVisibleLogicalRange: () => {}, getVisibleLogicalRange: () => null, timeToCoordinate: () => 10, subscribeVisibleLogicalRangeChange: () => {}, unsubscribeVisibleLogicalRangeChange: () => {} }),
    }),
  };
});

class FakeWS {
  onopen: (() => void) | null = null;
  onmessage: ((e: { data: string }) => void) | null = null;
  onclose: (() => void) | null = null;
  send() {}
  close() {}
}

const SUMMARY = { connected: true, venue: "paper", mode: "paper", open_pnl: "-12.5", open_positions: 1, currency: "USD", next_event: null, alerts: 0,
  kill_switch: false, awaiting_approval: 0, setup_done: true, source: { kind: "demo", label: "Practice prices" } };
const HOME: HomeData = { mode: "paper", kill_switch: false, risk_per_trade: 0.005, accounts: [{ venue: "paper", account: "paper-1", currency: "USD", balance: "5000.00",
  equity: "4987.50", today_pnl: "-12.50", today_pct: -0.0025, open_positions: 1, loss_limit: "150.00", loss_limit_pct: 0.03, loss_used: 0.083 }] };
const WATCH: WatchRow[] = [{ symbol: "XAUUSD.m", bid: "2412.10", ask: "2412.40", change_pct: 0.42, trend: "up", market: "Gold trends up.", tradeable: true, next_event: null },
  { symbol: "EURUSD.m", bid: "1.08540", ask: "1.08550", change_pct: -0.1, trend: "none", market: "Ranging.", tradeable: false, next_event: null }];
const EVENTS: CalendarEvent[] = [{ title: "CPI y/y", currency: "USD", time_utc: new Date(Date.now() + 7_200_000).toISOString(), impact: "high", actual: null, forecast: 3.1,
  previous: 3.2, unit: "%", surprise_text: null }];
const DETAIL: MarketDetail = { symbol: "XAUUSD.m", market: "Gold is in an uptrend on the daily chart.", tradeable: true, levels: ["Support 2,398.12-2,404.36"],
  layers: [{ timeframe: "D1", role: "bias", label: "trend_up", direction: 1, phase: 1, volatility: "normal" }, { timeframe: "H4", role: "setup", label: "range", direction: 0, phase: 1, volatility: "high" }],
  why: ["USD CPI y/y came in at 3.4% against 3.1% expected (higher than expected)."], unusual: null,
  last_event: { ...EVENTS[0], actual: 3.4, time_utc: new Date(Date.now() - 3_600_000).toISOString() }, next_event: EVENTS[0] };
const IDEA: Idea = { id: "s3", name: "Moving-average pullback", side: "buy", grade: "moderate", confidence: 0.6, rationale: ["Trend up on the daily chart"], entry: 1.1,
  order_type: "market", stop: 1.098, targets: [1.104], exit_plan: "", status: "paper", symbol: "EURUSD.m", timeframe: "H1", market: "Ranging.", currency: "USD",
  p_win: { point: 0.45, low: 0.42, high: 0.48, n: 1340, method: "metalabel", breakeven_after_costs: 0.36, band: "40-50%", text: "" },
  ticket: { ok: true, stop: "1.09800", entry: "1.10000", target: "1.10400", stop_pips: "20.0", budget: "25.00", lots: "0.05", risk: "10.00", risk_pct: 0.005,
    per_pip: "0.50", notional: "5500.00", notional_ccy: "USD", margin: "55.00", costs: "0.70", reward: "19.30", r: 2, breakeven: 0.357 } };
const TRADE: JournalTrade = { position_id: "x1", symbol: "EURUSD.m", side: "buy", opened_at: "2026-12-14T10:00:00Z", closed_at: "2026-12-14T14:00:00Z", lots: "0.05",
  entry: "1.10000", exit: "1.09800", planned_stop: "1.09800", planned_target: "1.10400", net: "-10.35", realised_r: "-1.03", strategy: "manual", tags: { venue: "paper" }, note: null };

const ROUTES = {
  "/v1/summary": SUMMARY, "/v1/home": HOME, "/v1/positions": [], "/v1/approvals": [], "/v1/watchlist": WATCH, "/v1/calendar": EVENTS,
  "/v1/markets/": DETAIL, "/v1/ideas": { ideas: [IDEA], markets: 2, cached: false }, "/v1/journal/debriefs": [], "/v1/journal": { trades: [TRADE], review: "1 trade closed." },
  "/v1/copy/traders": [], "/v1/copy/copies": [], "/v1/learn/glossary": {}, "/v1/learn/lessons": [], "/v1/learn/challenges": [], "/v1/learn/coach": { trades: 0, text: "No trades.", focus: "Next week.", lesson: null, lesson_title: null, flags: [] },
  "/v1/setup": {}, "/v1/strategies": [], "/v1/validations": [], "/v1/orders": [], "/v1/settings": { settings: { risk_per_trade: "0.005", daily_loss_lock: "0.03", max_open_positions: 5 } },
  "/v1/permissions": { state: { account: "paper", auto_paused: false }, auto_unlocked: false, auto_lock_reason: "" }, "/v1/accounts": {}, "/v1/backtests": [],
  "/v1/chart/": { symbol: "XAUUSD.m", timeframe: "H1", digits: 2, bars: [{ time: 1, open: 1, high: 2, low: 0.5, close: 1.5 }], ema50: [], ema200: [],
    overlays: { boxes: [{ from: 10, to: 20, start: 1, kind: "support", text: "Support 10-20" }], lines: [], labels: [] },
    markers: [{ time: 1, side: "buy", name: "Pullback", entry: 1.5, stop: 1, targets: [2.5], text: "Trend up", skipped: null }],
    explain: { market: "Gold is in an uptrend.", levels: ["Support 10-20"], chart: ["Uptrend, pulling back"], tradeable: true },
    strategies: { verdict: "trade", side: "buy", confidence: 0.5, p_win: null, reason: "", signals: [], range: null } },
};

beforeEach(() => (sessionStorage.setItem("tc.token", "t"), localStorage.clear(), vi.stubGlobal("WebSocket", FakeWS)));
afterEach(() => (cleanup(), vi.unstubAllGlobals()));

describe("best trade now", () => {
  const against = "Costs are too high: they take 20% of the money at risk.";
  const show = async (body: object) => {
    mockFetch({ "/v1/ideas/best": { setups: 3, markets: 5, warning: null, ...body } });
    render(<BestNow onSimulate={() => {}} />);
    fireEvent.click(screen.getByRole("button", { name: "Best trade now" }));
  };

  it("says no trade and why when the least bad setup is not good enough", async () => {
    await show({ good: false, idea: { ...IDEA, against: [against], cost_share: 0.2, test: null } });
    expect(await screen.findByText("No trade now")).toBeTruthy();
    expect(screen.getByText(against)).toBeTruthy();
    expect(screen.getByRole("article", { name: "buy EURUSD.m idea" })).toBeTruthy();
  });

  it("shows the test and cost of a good setup", async () => {
    await show({ good: true, idea: { ...IDEA, against: [], cost_share: 0.07, test: "120 trades, 45% won, +0.10R each after costs" } });
    expect(await screen.findByText("Best setup now")).toBeTruthy();
    expect(screen.getByText(/120 trades, 45% won/)).toBeTruthy();
    expect(screen.getByText("Costs take 7% of the money at risk.")).toBeTruthy();
  });

  it("says so when there is no setup at all", async () => {
    await show({ good: false, idea: null, setups: 0 });
    expect(await screen.findByText(/No strategy has a fresh setup on your 5 markets/)).toBeTruthy();
  });
});

describe("dashboard", () => {
  it("has the kill switch one click away on every screen", async () => {
    mockFetch(ROUTES);
    render(<Dashboard hasToken />);
    await screen.findByRole("heading", { name: "Home" });
    const nav = screen.getByRole("navigation", { name: "Screens" });
    for (const s of SCREENS) {
      fireEvent.click(within(nav).getByRole("button", { name: new RegExp(s.label) }));
      expect(await screen.findByRole("heading", { level: 1, name: s.label })).toBeTruthy();
      const kill = screen.getByRole("button", { name: "Kill switch: close all trades" });
      fireEvent.click(kill);
      expect(screen.getByRole("dialog", { name: /Stop all trading/ })).toBeTruthy();
      fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    }
  });

  it("simulates an idea in the planner with the idea's own stop, target and a fitting time limit", async () => {
    const runs: unknown[] = [];
    mockFetch({ ...ROUTES, "/v1/planner/run": (b: unknown) => (runs.push(b), { __status: 409, error: { code: "conflict", message: "Not enough price history" } }) });
    render(<Dashboard hasToken />);
    await screen.findByRole("heading", { name: "Home" });
    fireEvent.click(within(screen.getByRole("navigation")).getByRole("button", { name: /Ideas/ }));
    fireEvent.click(await screen.findByRole("button", { name: "Simulate" }));
    expect(await screen.findByRole("heading", { level: 1, name: "Planner" })).toBeTruthy();
    await waitFor(() => expect(runs).toHaveLength(1));
    expect(runs[0]).toMatchObject({ symbol: "EURUSD.M", direction: "buy", stop: "1.09800", target: "1.10400", time_limit: "P2D", capital: "4987" });
    expect(screen.getByText(/Using the idea from Moving-average pullback/)).toBeTruthy();
  });

  it("draws the chart with zones, averages, idea lines and explains it", async () => {
    mockFetch(ROUTES);
    drawn.series.length = 0;
    drawn.lines.length = 0;
    localStorage.setItem("tc.screen", "chart");
    render(<Dashboard hasToken />);
    expect(await screen.findByText("Gold is in an uptrend.")).toBeTruthy();
    await waitFor(() => expect(drawn.series).toContain("candles"));
    const lines = () => drawn.series.filter((s) => s === "line").length;
    const candles = () => drawn.series.filter((s) => s === "candles").length;
    expect(lines()).toBe(2 * candles()); // MA 50 and 200 with every drawing
    expect(drawn.lines).toEqual(expect.arrayContaining(["idea stop", "idea target"]));
    expect(drawn.markers).toBe(1);
    fireEvent.click(screen.getByLabelText("Moving averages 50/200"));
    expect(JSON.parse(localStorage.getItem("tc.layers") ?? "{}").averages).toBe(false);
    // the last drawing has candles and no moving-average lines (lines are added right after the candles)
    await waitFor(() => expect(drawn.series.at(-1)).toBe("candles"));
  });
});

describe("every number has a glossary term and a unit", () => {
  const wrap = (ui: React.ReactNode) => render(<LearnProvider enabled={false}>{ui}</LearnProvider>);

  it("Home", async () => {
    mockFetch(ROUTES);
    const { container } = wrap(<Home home={HOME} watch={WATCH} onMarket={() => {}} />);
    await screen.findByText("CPI y/y");
    expect(screen.getByRole("img", { name: /8% of today's loss limit used/ })).toBeTruthy();
    expect(uncovered(container)).toEqual([]);
  });

  it("Markets", async () => {
    mockFetch(ROUTES);
    const { container } = wrap(<Markets rows={WATCH} ticks={{}} selected="XAUUSD.m" onSelect={() => {}} onChart={() => {}} onPlan={() => {}} />);
    await screen.findByText(/Why is it moving/);
    expect(screen.getByText(/higher than expected/)).toBeTruthy();
    expect(uncovered(container)).toEqual([]);
  });

  it("an idea card, with the ticket in the spec's order", () => {
    const { container } = wrap(<IdeaCard idea={IDEA} onSimulate={() => {}} onSkip={() => {}} />);
    const items = within(screen.getByRole("list", { name: "Trade ticket" })).getAllByRole("listitem").map((li) => li.textContent);
    expect(items[0]).toBe("Wrong if price reaches 1.09800.");
    expect(items[1]).toBe("Cost of this trade if wrong: $10.00 (0.50%) = 1R.");
    expect(items[2]).toBe("$10.00 ÷ 20.0 pips = $0.50/pip → 0.05 lots.");
    expect(items[3]).toBe("Capital used: margin $55.00 on a position worth $5,500.00. This is not your risk.");
    expect(items[4]).toBe("Target 2.0R → needs to win 36% of the time after costs.");
    expect(screen.getByText(/1,340 similar setups/)).toBeTruthy();
    expect(screen.getByText("Moderate evidence")).toBeTruthy();
    expect(uncovered(container)).toEqual([]);
  });

  it("Journal, and a note is saved", async () => {
    const puts: unknown[] = [];
    mockFetch({ ...ROUTES, "/v1/journal/notes/": (b: unknown) => (puts.push(b), {}) });
    const { container } = wrap(<Journal currency="USD" onReplay={() => {}} />);
    fireEvent.click(await screen.findByRole("row", { name: /EURUSD\.m/ }));
    expect(uncovered(container)).toEqual([]);
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "Chased the move." } });
    fireEvent.click(screen.getByRole("button", { name: /Save note/ }));
    await waitFor(() => expect(puts).toEqual([{ text: "Chased the move." }]));
  });

  it("replaying a trade opens the chart at the time of the trade, without today's price", async () => {
    const day = 86_400, opened = Date.parse("2026-03-02T10:00:00Z") / 1000, hour = 3600;
    const bars = Array.from({ length: 30 }, (_, i) => ({ time: opened + (i - 10) * hour, open: 1, high: 2, low: 0.5, close: 1.5 }));
    const urls: string[] = [];
    mockFetch({ ...ROUTES, "/v1/chart/": { ...ROUTES["/v1/chart/"], bars } });
    const real = fetch;
    vi.stubGlobal("fetch", (u: string, i?: RequestInit) => (urls.push(u), real(u, i)));
    drawn.updates.length = 0;
    const replay = { opened, closed: opened + 4 * day, side: "buy" as const };
    wrap(<ChartView symbols={["EURUSD.m"]} symbol="EURUSD.m" onSymbol={() => {}} focus={[]} replay={replay} tick={{ bid: 9, at: opened + 300 * day }} />);
    await waitFor(() => expect(drawn.markers).toBe(2)); // the idea and the entry; the exit is after these candles
    expect(urls[0]).toContain("timeframe=H1");
    expect(new Date(decodeURIComponent(urls[0].split("until=")[1])).getTime() / 1000).toBe(opened + 4 * day + 40 * hour);
    expect(drawn.updates).toEqual([]);
    expect(replayTimeframe({ ...replay, closed: opened + hour })).toBe("M15");
    expect(replayTimeframe({ ...replay, closed: opened + 90 * day })).toBe("D1");
    expect(candleAt(bars, opened + 1800, hour)).toBe(opened);
    expect(candleAt(bars, opened - 20 * hour, hour)).toBeNull();
  });

  it("Journal saves the trades as a spreadsheet and says where", async () => {
    mockFetch({ ...ROUTES, "/v1/journal/export": { trades: 1, path: "C:\\data\\exports\\trades.csv" } });
    wrap(<Journal currency="USD" onReplay={() => {}} />);
    fireEvent.click(await screen.findByRole("button", { name: /spreadsheet/ }));
    expect((await screen.findByRole("status")).textContent).toBe("Saved 1 trade to C:\\data\\exports\\trades.csv");
  });
});

// WCAG 2 relative luminance and contrast ratio
const lum = (hex: string) => {
  const c = hex.replace("#", "").match(/../g)!.map((x) => parseInt(x, 16) / 255).map((v) => (v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4));
  return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2];
};
const ratio = (a: string, b: string) => {
  const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p);
  return (x + 0.05) / (y + 0.05);
};

describe("colour contrast (WCAG AA)", () => {
  const css = readFileSync(resolve(__dirname, "styles.css"), "utf-8");
  const themes = [...css.matchAll(/(:root|\[data-theme="light"\])[^{]*\{([^}]*)\}/g)].map((m) => ({
    name: m[1], vars: Object.fromEntries([...m[2].matchAll(/--([a-z0-9-]+):\s*(#[0-9a-fA-F]{6})/g)].map((v) => [v[1], v[2]])),
  }));

  it("text and signal colours reach 4.5:1 on the backgrounds in both themes", () => {
    expect(themes.length).toBeGreaterThanOrEqual(2);
    for (const { name, vars } of themes) {
      for (const bg of ["bg", "card", "card-2"]) {
        for (const fg of ["text", "muted", "gain", "loss", "warn", "info", "accent"]) {
          expect([name, fg, bg, ratio(vars[fg], vars[bg]) >= 4.5]).toEqual([name, fg, bg, true]);
        }
      }
      expect([name, "accent-text on accent", ratio(vars["accent-text"], vars.accent) >= 4.5]).toEqual([name, "accent-text on accent", true]);
    }
  });
});
