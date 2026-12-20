// T08 parts C–E in the UI: headlines labelled "typical reaction" (never a prediction), the 7-day events strip
// with no-trade windows, ideas paused for news, the calendar warning, and the write-only news keys in Settings.
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { NewsCard } from "./components/NewsCard";
import { Ideas } from "./dashboard/Ideas";
import { EventStrip, Headlines } from "./dashboard/Markets";
import { LearnProvider } from "./learn";
import { mockFetch } from "./test-utils";
import type { CalendarEvent, Idea, NewsHeadline, NewsSettings } from "./types";

afterEach(() => (cleanup(), vi.unstubAllGlobals(), sessionStorage.clear()));

const HEADLINE: NewsHeadline = {
  id: "a1", title: "ECB unexpectedly raises rates by 50 basis points", source: "Reuters", sources: ["Reuters", "AP"],
  url: "https://example.com/ecb", published: new Date(Date.now() - 300_000).toISOString(), category: "central_bank",
  importance: 5, assets: ["EURUSD"], typical_reaction: [{ asset: "EURUSD", direction: "up" }],
  explanation: "A surprise hike usually lifts the euro.", novelty: "new", method: "keyword rules",
};

const CPI: CalendarEvent = {
  title: "CPI m/m", currency: "USD", time_utc: new Date(Date.now() + 86_400_000).toISOString(), impact: "high",
  actual: null, forecast: 0.3, previous: 0.2, unit: "%", surprise_text: null, tier: 1,
  no_trade_from: new Date(Date.now() + 86_400_000 - 900_000).toISOString(), no_trade_until: new Date(Date.now() + 86_400_000 + 900_000).toISOString(),
};

describe("news in Markets", () => {
  it("labels direction hints as the typical reaction, never a prediction", () => {
    render(<LearnProvider><Headlines items={[HEADLINE]} /></LearnProvider>);
    expect(screen.getByText(/ECB unexpectedly raises/)).toBeTruthy();
    expect(screen.getByText(/Reuters, AP/)).toBeTruthy();
    expect(document.body.textContent).toMatch(/5 min ago/);
    expect(document.body.textContent).toMatch(/typical reaction: EURUSD up/);
    expect(document.body.textContent).toMatch(/It is not a prediction/);
    expect(document.body.textContent?.toLowerCase()).not.toMatch(/will (rise|fall|go up|go down)/);
  });

  it("shows the next 7 days with each no-trade window", () => {
    render(<LearnProvider><EventStrip events={[CPI]} /></LearnProvider>);
    expect(screen.getByText(/Next 7 days/)).toBeTruthy();
    const w = document.querySelector('[data-term="no_trade_window"]');
    expect(w?.textContent).toMatch(/no new trades \d\d?:\d\d.*–\d\d?:\d\d/);
    expect(document.querySelector(".impact-high")).toBeTruthy();
  });
});

const IDEA = { id: "s3", name: "Moving-average pullback", side: "buy", grade: "moderate", confidence: 0.6, rationale: ["Trend up"], entry: 1.1,
  order_type: "market", stop: 1.098, targets: [1.104], exit_plan: "", status: "paper", symbol: "EURUSD.m", timeframe: "H1", market: "Ranging.", currency: "USD",
  p_win: null, ticket: { ok: true, stop: "1.09800", entry: "1.10000", target: "1.10400", stop_pips: "20.0", budget: "25.00", lots: "0.05", risk: "10.00", risk_pct: 0.005,
    per_pip: "0.50", notional: "5500.00", notional_ccy: "USD", margin: "55.00", costs: "0.70", reward: "19.30", r: 2, breakeven: 0.357 } } as unknown as Idea;
const idea = (over: Partial<Idea>): Idea => ({ ...IDEA, ...over });

describe("ideas paused for news", () => {
  it("puts news pauses in their own group and shows the calendar warning", async () => {
    mockFetch({ "/v1/ideas": { ideas: [idea({ skipped: "Skipped: US CPI m/m in 20 min", news: true }), idea({ id: "breakout", skipped: "Odds below breakeven" })],
      markets: 5, cached: false, warning: "News calendar unavailable — check for events yourself." } });
    render(<LearnProvider><Ideas onSimulate={() => {}} /></LearnProvider>);
    await screen.findByText(/1 idea paused for news/);
    expect(screen.getByText("Skipped: US CPI m/m in 20 min")).toBeTruthy();
    expect(screen.getByText(/1 idea skipped by the odds check/)).toBeTruthy();
    expect(screen.getByRole("status").textContent).toBe("News calendar unavailable — check for events yourself.");
  });
});

const SETTINGS: NewsSettings = { central_banks: true, gdelt: false, alpaca: false, massive: false, cryptopanic: false, ai_tagging: true,
  daily_ai_budget_usd: 0.2, breaking_importance: 4, pause_minutes: 20, cut_intraday_risk: false, sensitive_window_hours: 2 };

describe("News sources settings", () => {
  it("saves toggles and sends keys to the vault without showing them again", async () => {
    const puts: unknown[] = [], creds: unknown[] = [];
    let keys: string[] = [];
    let current: unknown = SETTINGS;
    mockFetch({
      "/v1/news/settings": (b: unknown) => (b ? (puts.push(b), (current = b), { settings: b, status: { sources: [], notes: ["CryptoPanic needs your free token"], tagger: "keyword rules", ai_spent_today: 0, ai_budget: 0.2, tagger_note: null } })
        : { settings: current, keys }),
      "/v1/news": { headlines: [], status: null, calendar_warning: null },
      "/v1/credentials": (b: unknown) => (creds.push(b), (keys = ["cryptopanic_token"]), { id: "r1" }),
    });
    render(<NewsCard />);
    await screen.findByText("News sources");
    const box = await screen.findByLabelText(/CryptoPanic$/);
    fireEvent.click(box);
    await waitFor(() => expect(puts).toHaveLength(1));
    expect((puts[0] as NewsSettings).cryptopanic).toBe(true);
    await screen.findByText("CryptoPanic needs your free token");
    const field = screen.getByLabelText(/CryptoPanic token/) as HTMLInputElement;
    expect(field.type).toBe("password");
    fireEvent.change(field, { target: { value: "tok-123" } });
    fireEvent.click(screen.getByRole("button", { name: /Save cryptopanic token/ }));
    await waitFor(() => expect(creds).toEqual([{ kind: "cryptopanic_token", label: "CryptoPanic token", value: "tok-123" }]));
    await screen.findByText("(saved)");
    expect((screen.getByLabelText(/CryptoPanic token/) as HTMLInputElement).value).toBe("");
    expect(document.body.textContent).not.toContain("tok-123");
  });
});
