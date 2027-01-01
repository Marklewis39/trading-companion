import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "./App";
import { VerdictBadge } from "./components/bits";
import { isoDuration, money, parseDuration, pct, until } from "./format";
import { TradingPlanCard } from "./components/TradingPlanCard";
import { Onboarding, PermissionList } from "./tabs/Onboarding";
import type { TradingPlan } from "./types";
import { BacktestBox, LearnTab } from "./tabs/LearnTab";
import { GoalPlanner } from "./tabs/GoalPlanner";
import { DEFAULT_FORM, formError, PlanTab } from "./tabs/PlanTab";
import type { Plan } from "./types";

describe("format", () => {
  it("shows money with units and signs", () => {
    expect(money("1234.5")).toBe("$1,234.50");
    expect(money(-3, "USD", true)).toBe("−$3.00");
    expect(money(3, "USD", true)).toBe("+$3.00");
    expect(money("12", "EUR")).toBe("12.00 EUR");
    expect(money(null)).toBe("—");
    expect(pct(0.456)).toBe("46%");
  });
  it("round-trips durations", () => {
    expect(isoDuration(8, "hours")).toBe("PT8H");
    expect(isoDuration(2, "days")).toBe("P2D");
    expect(parseDuration("PT12H")).toEqual({ amount: 12, unit: "hours" });
    expect(parseDuration("P1DT12H")).toEqual({ amount: 36, unit: "hours" });
    expect(parseDuration("P3D")).toEqual({ amount: 3, unit: "days" });
    expect(parseDuration("PT45M")).toEqual({ amount: 45, unit: "minutes" });
    expect(until("2026-12-13T12:30:00Z", new Date("2026-12-13T10:25:00Z"))).toBe("in 2 h 05 min");
  });
  it("validates the planner form", () => {
    expect(formError(DEFAULT_FORM)).toBeNull();
    expect(formError({ ...DEFAULT_FORM, capital: "0" })).toMatch(/Capital/);
    expect(formError({ ...DEFAULT_FORM, amount: "5", unit: "minutes" })).toMatch(/10 minutes/);
    expect(formError({ ...DEFAULT_FORM, amount: "100", unit: "days" })).toMatch(/90 days/);
  });
});

describe("verdict badge", () => {
  it("never uses colour alone: icon and word for every verdict", () => {
    for (const v of ["go", "caution", "warn", "blocked"] as const) {
      const { container, unmount } = render(<VerdictBadge verdict={v} />);
      expect(container.querySelector("svg")).not.toBeNull();
      expect(container.textContent?.trim().length).toBeGreaterThan(1);
      unmount();
    }
  });
});

const PLAN: Plan = {
  id: "p1", symbol: "XAUUSD.m", side: "buy", direction_reason: "Daily uptrend", timeframe: "M15",
  entry: "2412.25", stop: "2404.10", target: "2420.50", lots: "0.03", risk_money: "24.60", reward_money: "24.10",
  costs: "0.75", margin: "72", verdict: "caution", reasons: ["Odds are close to a coin flip"], warnings: [],
  suggestions: [{ text: "Extend the time limit to 24 h", p_target: 0.58, ev: "3", stop: null, target_profit: null, time_limit: "PT24H", direction: null }],
  sim: { paths: 10000, p_target: 0.46, p_target_range: [0.45, 0.47], p_stop: 0.41, p_timeout: 0.13, ev: "-0.90", median: "0", p5: "-25", p95: "24", breakeven: 0.5, base_rate: null, base_rate_n: 0 },
  expires_at: "2026-12-13T10:02:00Z", confirmation: "BUY 0.03 XAUUSD.m. If the stop is hit you lose about 24.60 USD.",
  currency: "USD", venue: "paper", explain: {},
  chart: ["Uptrend, now pulling back. It holds while price stays above 2,398.40"],
  market: "Gold is in an uptrend on the daily chart, pulling back on the 4-hour, volatility high.",
  strategies: {
    verdict: "trade", side: "buy", confidence: 0.62, p_win: null, reason: "1 strategy family leans buy; none against.",
    signals: [{ id: "s3_ma_pullback", name: "Moving-average pullback", side: "buy", grade: "moderate", confidence: 0.62,
      rationale: ["Daily chart trends up", "Price dipped into the 20-50 EMA zone"], entry: 2412.25, order_type: "market",
      stop: 2404.1, targets: [2428.5], exit_plan: "Half at 2R, the rest trails.", status: "paper",
      p_win: { point: 0.55, low: 0.52, high: 0.57, n: 1340, method: "metalabel", breakeven_after_costs: 0.355, band: "50-60%",
        text: "50-60% · 1,340 similar setups · needs 36% to break even · model" } }],
    range: { horizon: 5, level: 0.8, low: 2380.1, high: 2441.9, last_close: 2412.25, coverage: 0.8, model: "har",
      text: "80% range for the next 5 bars: 2,380.10 to 2,441.90" },
  },
};

type Call = { url: string; body: unknown };
function mockFetch(routes: Record<string, unknown>): Call[] {
  const calls: Call[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    calls.push({ url, body });
    const key = Object.keys(routes).find((k) => url.startsWith(k));
    if (!key) return new Response(JSON.stringify({ error: { code: "not_found", message: "no" } }), { status: 404 });
    const r = routes[key];
    return new Response(JSON.stringify(typeof r === "function" ? (r as (b: unknown) => unknown)(body) : r), { status: 200 });
  }));
  return calls;
}

beforeEach(() => sessionStorage.setItem("tc.token", "t"));
afterEach(() => (cleanup(), vi.unstubAllGlobals()));

describe("plan tab", () => {
  it("suggests half risk after a losing run and uses it only when pressed", async () => {
    const recovery = { text: "You had 2 losses in a row.", losses: 2, to_recover: "20.00", currency: "USD", normal_risk: 0.005, advised_risk: 0.0025, max_risk: "2.50" };
    const calls = mockFetch({ "/v1/planner/run": { ...PLAN, recovery } });
    render(<PlanTab form={DEFAULT_FORM} setForm={() => {}} onSent={() => {}} />);
    fireEvent.click(screen.getByRole("button", { name: /simulate/i }));
    const half = await screen.findByRole("button", { name: /Plan with half risk/ });
    expect(calls[0].body).not.toHaveProperty("max_risk");
    fireEvent.click(half);
    await waitFor(() => expect(calls.length).toBe(2));
    expect(calls[1].body).toMatchObject({ max_risk: "2.50" });
  });

  it("names the strategy it picked, or says no trade", async () => {
    const picked = { id: "s6_orb", name: "Opening range breakout", why: ["Closed above the opening range"], test: "Past test: 210 trades. Not proven to make money.", proven: false };
    mockFetch({ "/v1/planner/run": { ...PLAN, strategies: { ...PLAN.strategies, picked } } });
    const first = render(<PlanTab form={DEFAULT_FORM} setForm={() => {}} onSent={() => {}} />);
    expect(screen.getByRole("option", { name: "Analyse and pick the best strategy" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /simulate/i }));
    const box = await screen.findByLabelText("Strategy picked");
    for (const t of ["Strategy: Opening range breakout", "Closed above the opening range", "Not proven to make money."]) expect(box.textContent).toContain(t);
    first.unmount();
    mockFetch({ "/v1/planner/run": { ...PLAN, side: null, sim: null, direction_reason: "No good trade now" } });
    render(<PlanTab form={DEFAULT_FORM} setForm={() => {}} onSent={() => {}} />);
    fireEvent.click(screen.getByRole("button", { name: /simulate/i }));
    expect(await screen.findByText(/NO TRADE/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /paper-trade/i })).toBeNull();
  });

  it("simulates, shows odds and money, applies a suggestion, paper-trades", async () => {
    const calls = mockFetch({ "/v1/planner/run": PLAN, "/v1/planner/p1:send": { state: "filled", reasons: [], paper: true } });
    let form = DEFAULT_FORM;
    const sent = vi.fn();
    const { rerender } = render(<PlanTab form={form} setForm={(f) => (form = f)} onSent={sent} />);
    fireEvent.click(screen.getByRole("button", { name: /simulate/i }));
    expect(await screen.findByText("Caution")).toBeTruthy();
    expect(screen.getByText("46%")).toBeTruthy();
    expect(screen.getByText("$24.60")).toBeTruthy();
    expect(screen.getByText("What the chart shows")).toBeTruthy();
    expect(screen.getByText(/Uptrend, now pulling back/)).toBeTruthy();
    expect(screen.getByText(/Gold is in an uptrend on the daily chart/)).toBeTruthy();
    expect(screen.getByText("Strategies lean buy")).toBeTruthy();
    expect(screen.getByText(/Moving-average pullback/)).toBeTruthy();
    expect(screen.getByText(/moderate evidence · paper only/)).toBeTruthy();
    expect(screen.getByText("Price dipped into the 20-50 EMA zone")).toBeTruthy();
    expect(screen.getByText(/50-60% chance/)).toBeTruthy(); // T27: a band, never a bare point
    expect(screen.getByText(/1,340 similar setups · needs 36% to break even/)).toBeTruthy();
    expect(screen.getByText(/80% range for the next 5 bars/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /real trade/i })).toBeNull(); // paper account: no real button
    expect(calls[0].body).toMatchObject({ symbol: "XAUUSD", capital: "1000", target_profit: "20", time_limit: "PT8H", direction: "auto" });
    fireEvent.click(screen.getByRole("button", { name: /Extend the time limit/ }));
    await waitFor(() => expect(calls.length).toBe(2));
    expect(calls[1].body).toMatchObject({ time_limit: "P1D" }); // 24 h, sent as one day
    rerender(<PlanTab form={form} setForm={(f) => (form = f)} onSent={sent} />);
    fireEvent.click(await screen.findByRole("button", { name: /Paper-trade it/ }));
    await waitFor(() => expect(sent).toHaveBeenCalledWith("Paper trade filled"));
    expect(calls[2].body).toEqual({ paper: true, confirmed: false });
  });

  it("asks for confirmation repeating the risk before a real trade", async () => {
    const calls = mockFetch({ "/v1/planner/run": { ...PLAN, venue: "live" }, "/v1/planner/p1:send": { state: "filled", reasons: [], paper: false } });
    render(<PlanTab form={DEFAULT_FORM} setForm={() => {}} onSent={() => {}} />);
    fireEvent.click(screen.getByRole("button", { name: /simulate/i }));
    fireEvent.click(await screen.findByRole("button", { name: /Place real trade/ }));
    expect(screen.getByRole("dialog").textContent).toMatch(/lose about 24.60 USD/);
    expect(calls.length).toBe(1); // nothing sent yet
    fireEvent.click(screen.getByRole("button", { name: /Yes, place it/ }));
    await waitFor(() => expect(calls[1]?.body).toEqual({ paper: false, confirmed: true }));
  });

  it("shows the core's refusal in plain words", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ error: { code: "conflict", message: "Not enough price history" } }), { status: 409 })));
    render(<PlanTab form={DEFAULT_FORM} setForm={() => {}} onSent={() => {}} />);
    fireEvent.click(screen.getByRole("button", { name: /simulate/i }));
    expect((await screen.findByRole("alert")).textContent).toMatch(/Not enough price history/);
  });
});

describe("app shell", () => {
  it("collapses to a mini bar with status, mode, P&L and next news", async () => {
    class FakeWS {
      onopen: (() => void) | null = null;
      onmessage: ((e: { data: string }) => void) | null = null;
      onclose: (() => void) | null = null;
      send() {}
      close() {}
    }
    vi.stubGlobal("WebSocket", FakeWS);
    mockFetch({
      "/v1/summary": { connected: true, venue: "paper", mode: "approve", open_pnl: "-12.5", open_positions: 1, currency: "USD",
        next_event: { title: "CPI", currency: "USD", time_utc: new Date(Date.now() + 3_600_000).toISOString() }, alerts: 0, kill_switch: false, awaiting_approval: 1 },
      "/v1/positions": [],
      "/v1/approvals": [],
      "/v1/watchlist": [],
    });
    render(<App hasToken />);
    expect(await screen.findByText("Approve")).toBeTruthy();
    expect(screen.getByText("−$12.50")).toBeTruthy();
    expect(screen.getByText(/USD news in/)).toBeTruthy();
    expect(screen.getByRole("button", { name: /Kill switch/ })).toBeTruthy(); // reachable from the panel header
    fireEvent.click(screen.getByRole("button", { name: /Collapse/ }));
    expect(screen.queryByRole("navigation")).toBeNull();
    expect(screen.getByRole("button", { name: /1 alerts/ })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /Expand/ }));
    expect(screen.getByRole("navigation")).toBeTruthy();
  });
});

describe("desktop shell", () => {
  beforeEach(() => vi.resetModules()); // App already imported ./shell before the flag below was set
  afterEach(() => {
    vi.resetModules();
    vi.doUnmock("@tauri-apps/api/core");
    vi.doUnmock("@tauri-apps/api/event");
    delete (window as unknown as Record<string, unknown>).__TAURI_INTERNALS__;
    sessionStorage.clear();
  });

  it("takes port and token from the core the window started, not from the URL", async () => {
    (window as unknown as Record<string, unknown>).__TAURI_INTERNALS__ = {};
    vi.doMock("@tauri-apps/api/core", () => ({ invoke: vi.fn(async () => ({ port: 50123, token: "abc" })) }));
    vi.doMock("@tauri-apps/api/event", () => ({ listen: vi.fn(async () => () => {}) }));
    const shell = await import("./shell");
    const api = await import("./api");
    expect(shell.inShell).toBe(true);
    expect(await shell.connectShell(() => {})).toBe(true);
    expect(sessionStorage.getItem("tc.token")).toBe("abc");
    const seen: string[] = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string) => (seen.push(url), new Response("{}"))));
    await api.api("/v1/health");
    expect(seen).toEqual(["http://127.0.0.1:50123/v1/health"]);
    vi.unstubAllGlobals();
  });

  it("loads the page afresh when the core was started again", async () => {
    (window as unknown as Record<string, unknown>).__TAURI_INTERNALS__ = {};
    const on: Record<string, (e: { payload: unknown }) => void> = {};
    vi.doMock("@tauri-apps/api/core", () => ({ invoke: vi.fn(async () => ({ port: 50123, token: "abc" })) }));
    vi.doMock("@tauri-apps/api/event", () => ({ listen: vi.fn(async (name: string, cb: (e: { payload: unknown }) => void) => ((on[name] = cb), () => {})) }));
    const reload = vi.fn();
    vi.stubGlobal("location", { ...window.location, reload });
    const shell = await import("./shell");
    const errors: string[] = [];
    expect(await shell.connectShell((m) => errors.push(m))).toBe(true);
    on["core-ready"]({ payload: { port: 50123, token: "abc" } }); // the first start, heard late
    expect(reload).not.toHaveBeenCalled();
    on["core-error"]({ payload: "The trading core stopped. Starting it again…" });
    expect(errors).toHaveLength(1);
    on["core-ready"]({ payload: { port: 50999, token: "def" } });
    expect(reload).toHaveBeenCalledOnce();
    expect(sessionStorage.getItem("tc.token")).toBe("def");
    vi.unstubAllGlobals();
  });

  it("is a no-op in a normal browser", async () => {
    const shell = await import("./shell");
    expect(shell.inShell).toBe(false);
    expect(await shell.connectShell(() => {})).toBe(false);
    await expect(shell.dock("left")).resolves.toBeUndefined();
  });
});

describe("first-time setup", () => {
  const SETUP = {
    onboarding: { done: false, risk_statement_accepted: false, experience: null, check_frequency: null, markets: [], risk_capital_ok: null, platform: "demo", mt5_terminal: null },
    source: { kind: "demo", label: "Practice prices (made up)" },
    terminals: [{ name: "HFM MetaTrader 5", path: "C:/Program Files/HFM MetaTrader 5/terminal64.exe" }],
    go_live_phrase: "I ACCEPT THE RISK",
  };

  it("needs the risk statement accepted, saves answers and offers the MT5 found on the PC", async () => {
    let ob = { ...SETUP.onboarding };
    const calls = mockFetch({
      "/v1/setup": (b: unknown) => (b ? ((ob = { ...ob, ...(b as object) }), { onboarding: ob, restart_needed: Boolean((b as { platform?: string }).platform === "mt5") }) : { ...SETUP, onboarding: ob }),
      "/v1/settings": { settings: { risk_per_trade: "0.005", daily_loss_lock: "0.03", max_open_positions: 5 } },
    });
    render(<Onboarding onDone={() => {}} />);
    expect(await screen.findByText(/Most retail traders/)).toBeTruthy();
    const next = screen.getByRole("button", { name: /Next/ }) as HTMLButtonElement;
    expect(next.disabled).toBe(true);
    fireEvent.click(screen.getByLabelText(/I understand/));
    await waitFor(() => expect(next.disabled).toBe(false));
    fireEvent.click(next);
    fireEvent.click(await screen.findByLabelText(/^New/));
    fireEvent.click(screen.getByLabelText(/Once a day/));
    await waitFor(() => expect((screen.getByRole("button", { name: /Next/ }) as HTMLButtonElement).disabled).toBe(false));
    expect(calls.some((c) => (c.body as { experience?: string })?.experience === "new")).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: /Next/ }));
    fireEvent.click(await screen.findByRole("button", { name: /Gold/ }));
    await waitFor(() => expect(ob.markets).toEqual(["gold"]));
    fireEvent.click(screen.getByRole("button", { name: /Next/ }));
    fireEvent.click(await screen.findByLabelText(/HFM MetaTrader 5/));
    await waitFor(() => expect(ob.platform).toBe("mt5"));
    expect(screen.getByText(/never asks for or stores your MT5 password/)).toBeTruthy();
  });

  it("starts a trading plan from a template and can drop it again", async () => {
    const template: TradingPlan = { name: "Trend dip buyer", side: "buy", entry: [{ if: "close_above_ema", n: 200 }, { if: "rsi_below", n: 2, level: 10 }],
      exit: { mode: "chandelier" }, stop: { mode: "atr", mult: 2 }, management: "breakeven_at_1R", risk: { risk_pct: 0.5, max_trades_per_day: 1 } };
    mockFetch({ "/v1/strategies/templates": [template] });
    const saved: unknown[] = [];
    const save = async (p: unknown) => (saved.push(p), true);
    const { rerender } = render(<TradingPlanCard save={save} />);
    fireEvent.click(await screen.findByLabelText("Trend dip buyer"));
    // only what the app really does: a fixed target, no moving stop, size from the user's own limits
    const mine = { ...template, exit: { mode: "fixed_R", r: 2 }, management: "set_and_forget", risk: { max_trades_per_day: 1 } };
    expect(saved).toEqual([mine]);
    rerender(<TradingPlanCard plan={mine} save={save} />);
    expect(screen.getByText("Price closes above its 200-candle average")).toBeTruthy();
    expect(screen.getByText(/can only trade on paper/)).toBeTruthy();
    fireEvent.click(screen.getByLabelText(/No plan for now/));
    expect(saved[1]).toEqual({});
  });

  it("lists what each permission allows and never offers withdrawals", () => {
    render(<PermissionList />);
    const never = screen.getByText("Withdraw or move money").closest("li")!;
    expect(never.textContent).toMatch(/Never/);
    expect(never.textContent).toMatch(/Withdraw, transfer or deposit. Ever./);
  });
});

describe("learn tab", () => {
  it("lists the strategy library with each card and says it is paper only", async () => {
    mockFetch({ "/v1/strategies": [{ id: "s1_turtle", name: "Turtle breakout", description: "Buys new highs.", grade: "strong",
      family: "trend", kind: "strategy", timeframes: ["D1"], expectation: "Wins only 35-40% of trades.", status: "paper",
      card: "# Turtle breakout\n\n## What it does\nBuys a 55-day high." }] });
    render(<LearnTab />);
    expect(await screen.findByText("Turtle breakout")).toBeTruthy();
    expect(screen.getByText(/Wins only 35-40% of trades/)).toBeTruthy();
    expect(screen.getByText(/All run on paper/)).toBeTruthy();
    expect(screen.getByText(/## What it does/)).toBeTruthy();
  });
});

describe("backtest box", () => {
  it("runs a backtest and shows the plain verdict", async () => {
    const calls = mockFetch({ "/v1/backtests": { id: "f1", verdict: { level: "bad", text: "Profitable before costs, not after costs." },
      strategies: ["s1_turtle"], names: ["Turtle breakout"], symbols: ["XAUUSD.m"], timeframe: "D1", start: "2018-01-01T00:00:00Z",
      end: "2026-01-01T00:00:00Z", metrics: { total_return: -0.04, max_drawdown: 0.12, win_rate: 0.35, trades: 64, expectancy_r: -0.1, cost_share: 1.4 },
      benchmarks: { random: { beaten_share: 0.4, runs: 100 } }, report: "C:/data/backtests/s1.html" } });
    render(<BacktestBox strategy={{ id: "s1_turtle", name: "Turtle breakout", description: "", grade: "strong", family: "trend",
      kind: "strategy", timeframes: ["D1", "H4"], expectation: "", status: "paper", card: "" }} />);
    fireEvent.click(screen.getByRole("button", { name: /Test on D1 history/ }));
    expect(await screen.findByText("Profitable before costs, not after costs.")).toBeTruthy();
    expect(screen.getByText(/64 trades, 35% winners, costs took 140% of the gross. Beat 40% of random-entry runs/)).toBeTruthy();
    expect(calls[0].body).toEqual({ strategy: "s1_turtle", symbols: ["XAUUSD"], timeframe: "D1" });
  });
});

describe("report card", () => {
  it("shows the approval checklist in plain words", async () => {
    const calls = mockFetch({ "/v1/validations": { strategy: { id: "s1_turtle", name: "Turtle breakout" }, symbols: ["XAUUSD"], timeframe: "D1",
      start: "2012-01-01", end: "2026-12-01", status: "paper", verdict: { level: "mixed", text: "Passed the history checks." },
      items: [{ n: 5, key: "edge", title: "Makes money after costs", level: "green", text: "0.20 R per trade.", blocks: true },
        { n: 12, key: "paper", title: "Paper-trading results", level: "amber", text: "needs 20 more trades", blocks: true },
        { n: 13, key: "events", title: "Around big news", level: "green", text: "No difference.", blocks: false }],
      params: {}, numbers: { oos_return: 0.12, oos_sharpe: 0.6, trades: 80, expectancy_r: 0.2, dsr: 0.97, pbo: 0.1, trials: 16, expected_sharpe: 0.3 },
      report: "C:/data/validations/v.html", event_sensitive: false } });
    render(<BacktestBox strategy={{ id: "s1_turtle", name: "Turtle breakout", description: "", grade: "strong", family: "trend",
      kind: "strategy", timeframes: ["D1"], expectation: "", status: "paper", card: "" }} />);
    fireEvent.click(screen.getByRole("button", { name: /Check for approval/ }));
    expect(await screen.findByText(/Paper only for now/)).toBeTruthy();
    expect(screen.getByText("Makes money after costs")).toBeTruthy();
    expect(screen.getByText("(for information)")).toBeTruthy();
    expect(screen.getByLabelText("amber")).toBeTruthy();
    expect(calls[0].body).toEqual({ strategy: "s1_turtle", symbols: ["XAUUSD"], timeframe: "D1" });
  });

  it("plans a goal and explains every number (T15)", async () => {
    const fan = { days: [0, 90, 180], p5: [1000, 950, 900], p25: [1000, 1000, 1010], p50: [1000, 1040, 1090], p75: [1000, 1080, 1160], p95: [1000, 1130, 1250] };
    const calls = mockFetch({
      "/v1/validations": [{ key: "k", strategy: "s1_turtle", status: "paper", symbols: ["XAUUSD"], timeframe: "D1", validated_at: "2026-12-01" }],
      "/v1/goals": { source: { strategies: ["s1_turtle"], statuses: ["paper"], trades: 300, per_day: 0.3, expectancy_r: 0.15, win_rate: 0.4, payoff: 2.2, kelly: 0.13 },
        sizing: { objective: "best_balance", risk: 0.006, refused: false, reason: "0.60% risk per trade gives the best median return for its worst-case drawdown.", kelly: 0.13, kelly_cap: 0.065 },
        risk: 0.006,
        numbers: [{ key: "p_target", label: "Chance of reaching the target", value: 0.31, format: "pct", text: "In 31% of the simulated futures the account reached +20% before the loss limit." },
          { key: "range", label: "Likely range", value: [-0.04, 0.22], format: "ret_range", text: "Eight in ten futures ended between -4.0% and +22.0%." }],
        feasibility: { label: "Ambitious", percentile: 0.7, text: "Ambitious: +20% in 6 months is better than its typical result." },
        stress: [{ key: "gap", label: "One 3R gap loss", text: "One 3R gap loss: 28% chance of the target." }],
        fan, histogram: { edges: [800, 1000, 1200, 1400], counts: [10, 60, 30] },
        suggestions: [{ kind: "target", text: "Lower the target to +8% (54% chance)" }],
        sanity: null, ruin: [{ risk: 0.01, p_lose_half: 0.01, median: 0.3, fan: { ...fan, trades: [0, 100, 200] }, text: "At 1% risk: median +30% after 200 trades." }],
        kelly_text: "Kelly upper bound 13.0% per trade.", warnings: ["Not approved by the validation lab: s1_turtle (paper)."],
        disclaimer: "Simulations are estimates based on past behaviour, not guarantees.", currency: "USD" },
    });
    render(<GoalPlanner />);
    fireEvent.click(await screen.findByRole("button", { name: /simulate the goal/i }));
    expect(await screen.findByText(/Ambitious: \+20% in 6 months/)).toBeTruthy();
    expect(screen.getByText("31%")).toBeTruthy();
    expect(screen.getByText(/In 31% of the simulated futures/)).toBeTruthy();
    expect(screen.getByText("-4.0% to 22.0%")).toBeTruthy();
    expect(screen.getByText("Lower the target to +8% (54% chance)")).toBeTruthy();
    expect(screen.getByText(/not guarantees/)).toBeTruthy();
    expect(screen.getByLabelText(/Account balance over the horizon/)).toBeTruthy();
    expect(calls.find((c) => c.url.startsWith("/v1/goals"))?.body).toEqual({ capital: "1000", target: 0.2, horizon_days: 180, max_loss: 0.1, objective: "best_balance", strategies: ["s1_turtle"] });
  });
});
