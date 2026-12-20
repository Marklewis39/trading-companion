// T30: every number in the Plan, Trades and Watch tabs has a glossary entry (automated check), plus learn mode.
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { LearnProvider, lessonForReason, Markdown } from "./learn";
import { LearnTab } from "./tabs/LearnTab";
import { PlanTab, DEFAULT_FORM } from "./tabs/PlanTab";
import { DebriefCard, TradesTab } from "./tabs/TradesTab";
import { WatchTab } from "./tabs/WatchTab";
import { mockFetch, uncovered } from "./test-utils";
import type { Debrief, OrderRow, Plan, PositionRow, WatchRow } from "./types";

const PLAN: Plan = {
  id: "p1", symbol: "XAUUSD.m", timeframe: "H1", side: "buy", direction_reason: "Uptrend on the daily chart", entry: "2412.25", stop: "2404.10",
  target: "2420.50", lots: "0.03", risk_money: "24.60", reward_money: "24.10", costs: "0.75", margin: "72", verdict: "caution",
  reasons: ["Odds are close to a coin flip"], warnings: [],
  suggestions: [{ text: "Extend the time limit to 24 h", p_target: 0.58, ev: "3", stop: null, target_profit: null, time_limit: "PT24H", direction: null }],
  sim: { paths: 10000, p_target: 0.46, p_target_range: [0.44, 0.48], p_stop: 0.41, p_timeout: 0.13, ev: "-0.90", median: "0", p5: "-25", p95: "24", breakeven: 0.5, base_rate: null, base_rate_n: 0 },
  expires_at: "2026-12-13T10:02:00Z", confirmation: "BUY 0.03 XAUUSD.m.", currency: "USD", venue: "paper", explain: {},
  chart: ["Uptrend, now pulling back. It holds while price stays above 2,398.40"], market: "Gold is in an uptrend.",
  strategies: {
    verdict: "trade", side: "buy", confidence: 0.62, p_win: 0.55, reason: "1 strategy family leans buy.",
    signals: [{ id: "s3", name: "Moving-average pullback", side: "buy", grade: "moderate", confidence: 0.62, rationale: ["Trend up"],
      entry: 2412.25, order_type: "market", stop: 2404.1, targets: [2428.5], exit_plan: "", status: "paper",
      p_win: { point: 0.55, low: 0.52, high: 0.57, n: 1340, method: "metalabel", breakeven_after_costs: 0.36, band: "50-60%", text: "50-60% · 1,340 similar setups" } }],
    range: { horizon: 5, level: 0.8, low: 2380.1, high: 2441.9, last_close: 2412.25, coverage: 0.8, model: "har", text: "80% range for the next 5 bars: 2,380.10 to 2,441.90" },
  },
};
const POSITIONS: PositionRow[] = [{ id: "x1", symbol: "EURUSD", side: "buy", lots: "0.10", open_price: "1.08000", stop_loss: "1.07800", take_profit: "1.08400",
  price: "1.08100", pnl: "10.00", to_stop: "0.00300", to_target: "0.00300", currency: "USD", venue: "paper", managed: true }];
const APPROVALS: OrderRow[] = [{ client_order_id: "o1", state: "awaiting_approval", approval_expires_at: "2099-01-01T00:00:00Z", warnings: [],
  intent: { symbol: "GBPUSD", side: "sell", lots: "0.05", stop_loss: "1.27500", take_profit: "1.26500" } }];
const WATCH: WatchRow[] = [{ symbol: "XAUUSD.m", bid: "2412.10", ask: "2412.40", change_pct: 0.42, trend: "up", market: "Gold trends up.", tradeable: true,
  next_event: { title: "US jobs report", time_utc: "2099-01-01T13:30:00Z", impact: "high" } }];
const DEBRIEF: Debrief = { position_id: "x0", symbol: "EURUSD", side: "buy", venue: "paper", closed_at: "2026-12-10T10:00:00Z", net: "-10.00", r: -1, outcome: "stop",
  headline: "Stopped out: BUY EURUSD, -10.00 (-1.00R).", plan_vs_reality: "The plan gave it a 46% chance to reach the target first; the stop was hit. One trade cannot confirm or disprove the odds.",
  stop: "The stop was respected: the loss stayed within the plan.", market: "Over 2.0 hours, price went at best 0.6R in the trade's favour and at worst 1.0R against it.",
  snapshot: { entry: 1.08, stop: 1.078, target: 1.084, exit: 1.078, best_r: 0.6, worst_r: 1 }, lesson_id: "reading-the-odds", lesson_title: "Reading the bot's odds",
  lesson_text: "Odds describe many repeats of a plan.", flags: [] };

beforeEach(() => sessionStorage.setItem("tc.token", "t"));
afterEach(() => (cleanup(), vi.unstubAllGlobals(), localStorage.clear()));

describe("glossary coverage", () => {
  it("covers every number in the Plan tab (normal and plain mode)", async () => {
    for (const plain of ["0", "1"]) {
      localStorage.setItem("tc.plain", plain);
      mockFetch({ "/v1/planner/run": PLAN, "/v1/learn/glossary": {}, "/v1/setup": { skill: "Intermediate" } });
      const { container, unmount } = render(<LearnProvider><PlanTab form={DEFAULT_FORM} setForm={() => {}} onSent={() => {}} /></LearnProvider>);
      fireEvent.click(screen.getByRole("button", { name: /simulate/i }));
      await screen.findByText("Caution");
      expect(uncovered(container)).toEqual([]);
      unmount();
    }
  });

  it("covers every number in the Trades and Watch tabs", async () => {
    mockFetch({ "/v1/journal/debriefs": [DEBRIEF], "/v1/learn/glossary": {}, "/v1/setup": {} });
    const t = render(<LearnProvider><TradesTab positions={POSITIONS} approvals={APPROVALS} refresh={() => {}} /></LearnProvider>);
    await screen.findByText(/Stopped out/);
    expect(uncovered(t.container)).toEqual([]);
    t.unmount();
    const w = render(<LearnProvider><WatchTab rows={WATCH} ticks={{}} onPlan={() => {}} /></LearnProvider>);
    expect(uncovered(w.container)).toEqual([]);
  });
});

describe("learn mode", () => {
  it("explains a number in one tap and switches to plain sentences", async () => {
    mockFetch({ "/v1/planner/run": PLAN, "/v1/setup": { skill: "Beginner" },
      "/v1/learn/glossary": { stop_loss: { key: "stop_loss", term: "Stop-loss", short: "The price where the trade closes by itself if it goes wrong.", lesson: "stops-and-targets" } } });
    render(<LearnProvider><PlanTab form={DEFAULT_FORM} setForm={() => {}} onSent={() => {}} /></LearnProvider>);
    fireEvent.click(screen.getByRole("button", { name: /simulate/i }));
    // a beginner gets plain sentences and no advanced strategy box
    expect(await screen.findByText(/If gold falls to/)).toBeTruthy();
    expect(screen.getByText(/losing about/)).toBeTruthy();
    expect(screen.queryByText(/Moving-average pullback/)).toBeNull();
    fireEvent.click(await screen.findByRole("button", { name: /Stop-loss: tap to explain/ }));
    expect(screen.getByRole("tooltip").textContent).toContain("closes by itself if it goes wrong");
    expect(screen.getByRole("tooltip").textContent).toContain("Stops and targets");
  });

  it("shows a debrief with plan vs reality and one lesson", () => {
    render(<DebriefCard d={DEBRIEF} />);
    expect(screen.getByText(/46% chance to reach the target first/)).toBeTruthy();
    expect(screen.getByText(/Lesson: Reading the bot's odds/)).toBeTruthy();
    expect(screen.getByRole("img").getAttribute("aria-label")).toContain("stop 1.078");
  });

  it("opens a lesson, takes the quiz and shows the coach and challenges", async () => {
    mockFetch({
      "/v1/learn/coach": { trades: 3, text: "3 trades closed: 1 winners, 33%.\nNext week, keep following the plan exactly.", focus: "Next week, keep following the plan exactly.", lesson: "reading-the-odds", lesson_title: "Reading the bot's odds", flags: [] },
      "/v1/learn/lessons/what-moves-prices/quiz": { score: 1, passed: true, results: [{ correct: true, answer: 0, why: "A price is where they agreed." }] },
      "/v1/learn/lessons/what-moves-prices": { id: "what-moves-prices", title: "What moves prices", minutes: 3, takeaway: "Nobody knows the next move.", body: "## A price is an agreement\n\nBuyers and sellers.\n\n- **News**: rates\n- Big players", quiz: [{ q: "Why does a price go up?", options: ["More buyers", "The broker"] }] },
      "/v1/learn/lessons": [{ id: "what-moves-prices", order: 1, title: "What moves prices", minutes: 3, takeaway: "", done: false, score: null, unlocked: true, suggested: null },
        { id: "psychology", order: 10, title: "Psychology and the 10 common mistakes", minutes: 5, takeaway: "", done: false, score: null, unlocked: true, suggested: "1 trade opened within an hour of a loss" }],
      "/v1/learn/challenges": [{ id: "careful-ten", title: "Ten careful paper trades", rules: "Risk at most 1%.", goal: 10, started: true, progress: 3, done: false }],
      "/v1/learn/glossary": {}, "/v1/setup": {}, "/v1/validations": [], "/v1/strategies": [],
    });
    render(<LearnProvider><LearnTab /></LearnProvider>);
    expect(await screen.findByText(/Focus:/)).toBeTruthy();
    expect(screen.getByText(/Suggested for you: 1 trade opened within an hour/)).toBeTruthy();
    expect(await screen.findByText("3 of 10")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /What moves prices/ }));
    expect(await screen.findByText("A price is an agreement")).toBeTruthy();
    fireEvent.click(screen.getByLabelText("More buyers"));
    fireEvent.click(screen.getByRole("button", { name: /check my answers/i }));
    expect(await screen.findByText(/Lesson done/)).toBeTruthy();
    expect(screen.getByText(/A price is where they agreed/)).toBeTruthy();
  });

  it("links verdict reasons to the lesson that explains them", async () => {
    expect(lessonForReason("Spread 2.1 is more than 25% of the reward")).toBe("orders-and-spreads");
    expect(lessonForReason("I can't build this plan: even the smallest size (0.01 lots) would risk 14.05")).toBe("risk-per-trade");
    expect(lessonForReason("The target is less than 1.5 times the stop")).toBe("stops-and-targets");
    expect(lessonForReason("I can't place this: Target is only 0.28x the risk (minimum 1.5)")).toBe("stops-and-targets");
    expect(lessonForReason("Odds are close to a coin flip")).toBe("reading-the-odds");
    expect(lessonForReason("A major news release falls inside your time limit")).toBe("news-and-volatility");
    mockFetch({ "/v1/planner/run": PLAN, "/v1/setup": {}, "/v1/learn/glossary": {},
      "/v1/learn/lessons": [{ id: "reading-the-odds", order: 9, title: "Reading the bot's odds", minutes: 4, takeaway: "Odds describe many repeats of a plan.", done: false, score: null, unlocked: false, suggested: null }] });
    render(<LearnProvider><PlanTab form={DEFAULT_FORM} setForm={() => {}} onSent={() => {}} /></LearnProvider>);
    fireEvent.click(screen.getByRole("button", { name: /simulate/i }));
    expect(await screen.findByText(/Why it matters: Odds describe many repeats of a plan. \(Learn tab, lesson 9/)).toBeTruthy();
  });

  it("renders lesson Markdown safely", () => {
    const { container } = render(<Markdown text={"## Title\n\nText with **bold** and <script>x</script>.\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n1. one\n2. two"} />);
    expect(container.querySelector("script")).toBeNull();
    expect(container.querySelector("strong")?.textContent).toBe("bold");
    expect(container.querySelectorAll("td")).toHaveLength(2);
    expect(container.querySelectorAll("ol li")).toHaveLength(2);
  });
});
