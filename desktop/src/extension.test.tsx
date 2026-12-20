// T24: the browser extension. It lives in ../extension; its tests run with the panel's.
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ChromeApi, Tab } from "../extension/chrome";
import { clean, detect, siteOf } from "../extension/symbols";
import { ExtensionCard } from "./components/ExtensionCard";
import { mockFetch } from "./test-utils";

describe("which market is on the screen", () => {
  it.each([
    ["https://www.tradingview.com/chart/?symbol=OANDA%3AXAUUSD", "Live stock charts", "XAUUSD"],
    ["https://www.tradingview.com/chart/abc/?symbol=OANDA%3AEURUSD", "XAUUSD 2,650.12 ▲ +0.5% Unnamed", "XAUUSD"],
    ["https://www.tradingview.com/symbols/OANDA-XAUUSD/", "Gold Spot price today", "XAUUSD"],
    ["https://www.tradingview.com/chart/?symbol=BINANCE%3ABTCUSDT.P", "", "BTCUSDT"],
    ["https://www.binance.com/en/trade/BTC_USDT?type=spot", "", "BTCUSDT"],
    ["https://www.binance.com/en/futures/ETHUSDT", "", "ETHUSDT"],
    ["https://www.bybit.com/trade/spot/BTC/USDT", "", "BTCUSDT"],
    ["https://www.bybit.com/trade/usdt/ETHUSDT", "", "ETHUSDT"],
    ["https://www.okx.com/trade-swap/btc-usdt-swap", "", "BTCUSDT"],
    ["https://www.tradingview.com/news/", "News 2026 all", null],
    ["https://www.binance.com/en/my/wallet", "", null],
    ["https://tradingview.com.evil.example/chart/?symbol=XAUUSD", "XAUUSD 2,650", null],
    ["http://www.tradingview.com/chart/?symbol=XAUUSD", "", null],
    [undefined, undefined, null],
  ])("%s", (url, title, want) => expect(detect(url, title)).toBe(want));

  it("never passes on text that is no symbol", () => {
    expect(clean("../../etc")).toBeNull();
    expect(clean("<script>")).toBeNull();
    expect(siteOf("https://notbinance.com/")).toBeNull();
  });
});

const SUMMARY = { connected: true, venue: "paper", mode: "approve", open_pnl: "12.5", open_positions: 0, currency: "USD", next_event: null, alerts: 0, kill_switch: false, awaiting_approval: 1 };
const DETAIL = (symbol: string) => ({ symbol, market: `${symbol} rises on the daily chart.`, tradeable: true, layers: [], levels: ["2,640 held three times"], why: ["Ordinary trading."], unusual: null, last_event: null, next_event: null });
const ORDER = { client_order_id: "o1", intent: { side: "buy", lots: "0.1", symbol: "XAUUSD", stop_loss: "2640", take_profit: "2670" } };
const PORT = "http://127.0.0.1:47812"; // the second of the five ports

let stored: Record<string, unknown>;
let tab: Tab;
let moved: (() => void)[];

function browser(): void {
  stored = {};
  tab = { url: "https://www.tradingview.com/chart/", title: "XAUUSD 2,650.12 ▲ +0.5% Unnamed" };
  moved = [];
  const on = { addListener: (f: () => void) => void moved.push(f), removeListener: () => undefined };
  const chrome: ChromeApi = {
    runtime: { id: "knkjcfmcfiagjcpahicldlnkcdhfbinm" },
    sidePanel: { setPanelBehavior: async () => undefined },
    storage: { local: { get: async (k) => (k in stored ? { [k]: stored[k] } : {}), set: async (v) => void Object.assign(stored, v), remove: async (k) => void delete stored[k] } },
    permissions: { contains: async () => true, request: async () => true },
    tabs: { query: async () => [tab], onActivated: on, onUpdated: on },
  };
  vi.stubGlobal("chrome", chrome);
  vi.stubGlobal("WebSocket", class { close() {} });
}

beforeEach(() => (vi.resetModules(), sessionStorage.clear(), browser()));
afterEach(() => (cleanup(), vi.unstubAllGlobals()));

const panel = async () => {
  const { SidePanel } = await import("../extension/SidePanel");
  render(<SidePanel />);
};
const unpaired = { __status: 403, error: { code: "bad_origin", message: "no" } };

describe("side panel", () => {
  it("says so when the app is not running", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => Promise.reject(new TypeError("refused"))));
    await panel();
    await screen.findByText("Start the app");
  });

  it("shows nothing before pairing, then the market of the tab, and follows the tab", async () => {
    let known = false;
    const asked: string[] = [];
    const sent: unknown[] = [];
    const only = (v: unknown) => () => (known ? v : unpaired);
    mockFetch({
      [`${PORT}/v1/health`]: only({ status: "ok" }),
      [`${PORT}/v1/pairing/complete`]: (b: unknown) => (sent.push(b), (known = true), { token: "secret-token" }),
      [`${PORT}/v1/summary`]: only(SUMMARY),
      [`${PORT}/v1/positions`]: only([]),
      [`${PORT}/v1/approvals/o1:approve`]: () => (asked.push("approve"), { state: "rejected", reasons: ["the price moved away"] }),
      [`${PORT}/v1/approvals`]: only([ORDER]),
      [`${PORT}/v1/watchlist`]: only([]),
      [`${PORT}/v1/markets/XAUUSD`]: () => (asked.push("XAUUSD"), DETAIL("XAUUSD")),
      [`${PORT}/v1/markets/EURUSD`]: () => (asked.push("EURUSD"), DETAIL("EURUSD")),
    });
    await panel();
    fireEvent.change(await screen.findByLabelText("Code"), { target: { value: "123456" } });
    expect(asked).toEqual([]);
    fireEvent.click(screen.getByText("Connect"));
    await screen.findByText("XAUUSD rises on the daily chart.");
    expect(sent).toEqual([{ extension_id: "knkjcfmcfiagjcpahicldlnkcdhfbinm", code: "123456" }]);
    expect(stored).toEqual({ token: "secret-token" });

    // approving goes to the app, whose own risk check can still refuse it
    fireEvent.click(await screen.findByRole("button", { name: "Approve" }));
    await screen.findByText("Refused: the price moved away");

    tab = { url: "https://www.tradingview.com/chart/", title: "EURUSD 1.0800 ▼ −0.1% Unnamed" };
    moved.forEach((f) => f());
    await screen.findByText("EURUSD rises on the daily chart.");
    // it plans, but has no button that places a trade or lifts a stop
    expect(screen.getByText("Fill in & simulate")).toBeTruthy();
    expect(screen.queryByText("Place real trade")).toBeNull();
  });

  it("forgets its key when it was disconnected in the app", async () => {
    stored = { token: "old" };
    mockFetch({ [`${PORT}/v1/health`]: { __status: 401, error: { code: "unauthorized", message: "no" } } });
    await panel();
    await screen.findByText("Connect to your app");
    expect(stored).toEqual({});
  });
});

describe("settings card", () => {
  it("shows the code and disconnects", async () => {
    let paired: string[] = [];
    mockFetch({ "/v1/pairing/start": { code: "042137" }, "/v1/pairing/abc": () => ((paired = []), { revoked: 1 }), "/v1/pairing": () => ({ extension_id: "abc", paired }) });
    render(<ExtensionCard />);
    fireEvent.click(await screen.findByText("Connect the browser"));
    await screen.findByText("042137");
    paired = ["abc"];
    await screen.findByText("Connected", {}, { timeout: 3000 });
    expect(screen.queryByText("042137")).toBeNull();
    fireEvent.click(screen.getByText("Disconnect"));
    await waitFor(() => expect(screen.getByText("Connect the browser")).toBeTruthy());
  });
});
