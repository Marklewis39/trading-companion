// T18: the copy-trading screen. Import, verdict with reasons, danger checks, every number with a glossary term.
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Copier } from "./dashboard/Copier";
import { Card, CopyTrading } from "./dashboard/CopyTrading";
import { LearnProvider } from "./learn";
import { mockFetch, uncovered } from "./test-utils";
import type { CopyRow, TraderCard, TraderRow } from "./types";

const CARD: TraderCard = {
  id: "0123456789ab", name: "Doubles up", verdict: "Avoid", score: 6, source: "csv", currency: "USD", analysed_at: "2026-12-20T10:00:00Z",
  reasons: ["After a loss, trades are 3.7x the size of trades after a win."], gates: [{ key: "months", label: "At least 12 months of history", ok: true }, { key: "skill", label: "Odds that the skill is real: at least 95%", ok: false }],
  detectors: [
    { key: "martingale", name: "Martingale (bigger after losses)", score: 1, text: "Grows after losses.", critical: true, measured: true, evidence: ["17", "18"], level: "red" },
    { key: "hidden_drawdown", name: "Hidden losses in open trades", score: 0, text: "Not fully checked.", critical: true, measured: false, evidence: [], level: "unknown" },
  ],
  chart: { dates: ["2023-01-02", "2023-06-01", "2024-01-02"], equity: [100, 90, 87], balance: [100, 95, 90] }, copy: { share: 0, text: "No money: the danger signs come first." },
  screened: 1, notes: ["No matching price history for EURUSD."], disclaimer: "Past results do not predict future ones.",
  metrics: { months: 23.1, trades: 1146, open_trades: 0, total_return: -0.127, max_drawdown: 0.146, dsr: 0.03, win_rate: 0.49, profit_factor: 0.75, sharpe: -1.1,
    max_leverage: 7.6, net_profit: -6345.05, monthly_returns: { "2023-01": 0.012, "2023-02": -0.03 } },
};
const ROW: TraderRow = { id: CARD.id, name: CARD.name, verdict: "Avoid", score: 6, source: "csv", currency: "USD", analysed_at: CARD.analysed_at, reason: CARD.reasons[0],
  months: 23.1, trades: 1146, total_return: -0.127, max_drawdown: 0.146 };
const COPY: CopyRow = {
  id: "0123456789ab-1", name: "Steady", trader_id: CARD.id, status: "active", reason: "", trouble: "", started: "2026-12-20T10:00:00Z", currency: "USD",
  money: "250.00", result: "-3.20", finished_result: "-1.10", trader_result: "0.40", slippage: "1.50", copied: 2, skipped: 1, open: 1, warnings: [],
  watch: "", settings: { allocation: "0.05", mode: "equity_ratio" },
  events: [
    { at: "2026-12-20T10:05:00Z", kind: "skipped", text: "Not copied: it was opened 45 seconds ago, and the limit is 30 seconds", symbol: "EURUSD", trader_price: "1.08000", our_price: null, cost: null },
    { at: "2026-12-20T10:01:00Z", kind: "copied", text: "Bought 0.02 lots", symbol: "EURUSD", trader_price: "1.08000", our_price: "1.08010", cost: "0.20" },
  ],
};
const wrap = (ui: React.ReactNode) => render(<LearnProvider enabled={false}>{ui}</LearnProvider>);

beforeEach(() => sessionStorage.setItem("tc.token", "t"));
afterEach(() => (cleanup(), vi.unstubAllGlobals()));

describe("copy trading", () => {
  it("shows the verdict, the reason and the checks, every number explained", () => {
    const { container } = wrap(<Card c={CARD} onForget={() => {}} />);
    expect(screen.getByText("Too dangerous")).toBeTruthy();
    expect(screen.getByText(/3\.7x the size/)).toBeTruthy();
    expect(screen.getByText("Danger")).toBeTruthy();
    expect(screen.getByText("Not checked")).toBeTruthy(); // unknown is never shown as clear
    expect(screen.getByText(/Trade numbers: 17, 18/)).toBeTruthy();
    expect(screen.getByRole("img", { name: /100 grew to 87 with open trades and 90 without/ })).toBeTruthy();
    expect(uncovered(container)).toEqual([]);
  });

  it("sends the chosen file and how many traders were looked at, then lists the result", async () => {
    const sent: Record<string, unknown>[] = [];
    mockFetch({ "/v1/copy/traders:import": (b: Record<string, unknown>) => (sent.push(b), CARD), "/v1/copy/traders": () => (sent.length ? [ROW] : []) });
    const { container } = wrap(<CopyTrading />);
    await screen.findByText(/No traders checked yet/);
    fireEvent.change(screen.getByLabelText("History file"), { target: { files: [new File(["a,b"], "Doubles up.csv")] } });
    fireEvent.change(screen.getByLabelText("Traders you looked at before choosing"), { target: { value: "40" } });
    fireEvent.click(screen.getByRole("button", { name: /Check this history/ }));
    await screen.findByRole("heading", { name: "Traders you checked" });
    expect(sent).toEqual([{ name: "Doubles up", screened: 40, content: btoa("a,b") }]);
    expect(uncovered(container)).toEqual([]);
  });

  it("says in plain words why a file cannot be used", async () => {
    mockFetch({ "/v1/copy/traders:from-account": { __status: 422, error: { code: "invalid", message: "No MetaTrader 5 account is connected." } }, "/v1/copy/traders": [] });
    wrap(<CopyTrading />);
    fireEvent.click(await screen.findByRole("button", { name: /Check the account open in MT5/ }));
    expect((await screen.findByRole("alert")).textContent).toBe("No MetaTrader 5 account is connected.");
  });

  it("asks before deleting a saved report", async () => {
    const gone = vi.fn();
    wrap(<Card c={CARD} onForget={gone} />);
    fireEvent.click(screen.getByRole("button", { name: "Remove Doubles up" }));
    expect(gone).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(gone).toHaveBeenCalledOnce());
  });
});

describe("copier", () => {
  it("starts on paper with percentages turned into shares, and says why it is refused", async () => {
    const sent: unknown[] = [];
    mockFetch({ "/v1/copy/copies": (b: unknown) => (b ? (sent.push(b), { __status: 422, error: { code: "invalid", message: "This trader is rated Avoid." } }) : []) });
    wrap(<Copier />);
    fireEvent.change(screen.getByLabelText(/Share of your paper account/), { target: { value: "10" } });
    fireEvent.change(screen.getByLabelText("Trade size"), { target: { value: "risk" } });
    fireEvent.click(screen.getByRole("button", { name: /Start copying on paper/ }));
    expect((await screen.findByRole("alert")).textContent).toBe("This trader is rated Avoid.");
    expect(sent).toEqual([{ name: "Open MT5 account", accept_unproven: false, settings: { allocation: 0.1, max_drawdown: 0.15, copy_existing: false, mode: "risk", risk: 0.01 } }]);
  });

  it("shows both results and the skipped trade, every number explained", async () => {
    mockFetch({ "/v1/copy/copies": [COPY] });
    const { container } = wrap(<Copier />);
    expect(await screen.findByText(/opened 45 seconds ago/)).toBeTruthy();
    expect(screen.getByText("Paper")).toBeTruthy();
    expect(screen.getByText(/at the trader's own prices/)).toBeTruthy();
    expect(uncovered(container)).toEqual([]);
  });

  it("asks what to do with open copies before stopping", async () => {
    const stops: unknown[] = [];
    mockFetch({ "/v1/copy/copies": [COPY], "/v1/copy/copies/0123456789ab-1:stop": (b: unknown) => (stops.push(b), COPY) });
    wrap(<Copier />);
    fireEvent.click(await screen.findByRole("button", { name: "Stop" }));
    expect(stops).toEqual([]);
    fireEvent.click(screen.getByRole("button", { name: "Stop, keep them with their stops" }));
    await waitFor(() => expect(stops).toEqual([{ close: false }]));
  });
});
