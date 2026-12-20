// T06: choosing a platform, keys that go one way, and manual mode's tickets.
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ManualCard } from "./components/ManualCard";
import { PlatformSetup } from "./components/PlatformSetup";
import { mockFetch, uncovered } from "./test-utils";
import type { SetupInfo } from "./types";

afterEach(() => (cleanup(), vi.unstubAllGlobals()));

const info = (platform: string, platform_settings = {}): SetupInfo => ({
  onboarding: { done: false, risk_statement_accepted: true, experience: "new", check_frequency: "daily", markets: [], risk_capital_ok: null, platform, platform_settings, mt5_terminal: null },
  source: { kind: "demo", label: "Practice" },
  terminals: [],
  go_live_phrase: "x",
  platforms: [
    { id: "deriv", name: "Live prices, no account", about: "Real prices.", steps: ["Nothing to set up."], choices: [], secrets: [] },
    {
      id: "crypto", name: "Crypto exchange", about: "Coins.", steps: ["Never switch on withdrawals."],
      choices: [
        { key: "exchange", label: "Exchange", only_if: null, options: [{ value: "binance", label: "Binance" }, { value: "okx", label: "OKX" }] },
        { key: "access", label: "Account", only_if: null, options: [{ value: "prices", label: "Prices only" }, { value: "testnet", label: "Testnet" }] },
      ],
      secrets: [
        { kind: "exchange_api_key", label: "API key", only_if: { key: "access", values: ["testnet"] }, optional: false, saved: null },
        { kind: "exchange_passphrase", label: "Passphrase", only_if: { key: "exchange", values: ["okx"] }, optional: true, saved: "…a1b2" },
      ],
    },
  ],
});

describe("choosing a platform", () => {
  it("saves the choice and asks for a key only when one is needed", () => {
    const save = vi.fn(async () => true);
    const { rerender } = render(<PlatformSetup info={info("demo")} save={save} reload={async () => {}} />);
    fireEvent.click(screen.getByLabelText(/Crypto exchange/));
    expect(save).toHaveBeenCalledWith({ platform: "crypto", mt5_terminal: null, platform_settings: {} });
    rerender(<PlatformSetup info={info("crypto")} save={save} reload={async () => {}} />);
    expect(screen.queryByLabelText(/API key/)).toBeNull();
    fireEvent.change(screen.getByLabelText("Account"), { target: { value: "testnet" } });
    expect(save).toHaveBeenLastCalledWith({ platform: "crypto", platform_settings: { access: "testnet" } });
    rerender(<PlatformSetup info={info("crypto", { access: "testnet", exchange: "okx" })} save={save} reload={async () => {}} />);
    expect((screen.getByLabelText(/API key/) as HTMLInputElement).type).toBe("password");
    expect(screen.getByText(/ends in a1b2/)).toBeTruthy();
  });

  it("sends a key to the vault, empties the box, and reports the connection test", async () => {
    const stored: unknown[] = [];
    mockFetch({
      "/v1/credentials": (b: unknown) => (stored.push(b), { id: "c" }),
      "/v1/setup/test": { ok: true, label: "Binance · TESTNET", markets: 412, balance: "10000", currency: "USDT" },
    });
    const { container } = render(<PlatformSetup info={info("crypto", { access: "testnet" })} save={async () => true} reload={async () => {}} />);
    const box = screen.getByLabelText(/API key/) as HTMLInputElement;
    fireEvent.change(box, { target: { value: "test-key-12345" } });
    fireEvent.click(screen.getByRole("button", { name: /Save API key/ }));
    await waitFor(() => expect(box.value).toBe(""));
    expect(stored).toEqual([{ kind: "exchange_api_key", label: "Crypto exchange: API key", value: "test-key-12345" }]);
    fireEvent.click(screen.getByRole("button", { name: /Test the connection/ }));
    expect((await screen.findByRole("status")).textContent).toMatch(/It works: Binance · TESTNET. 412 markets found. Balance \$10,000.00/);
    expect(uncovered(container)).toEqual([]);
  });
});

const ACCOUNT = { balance: "5000.00", equity: "4990.00", currency: "USD", leverage: "100", can_change_currency: true };
const VIEW = {
  on: true,
  account: ACCOUNT,
  tickets: [{ id: "t1", kind: "open", symbol: "XAUUSD", price: "2400.2", text: "BUY XAUUSD now at market\nSize: 0.1 lots\nStop loss: 2390\nRisk: 102.00 USD (2.04%)" }],
  positions: [{ id: "p1", symbol: "EURUSD", side: "buy", stop_loss: "1.08", take_profit: "1.1", touched: "stop" }],
};

describe("manual mode", () => {
  it("shows nothing when it is off", async () => {
    mockFetch({ "/v1/manual": { on: false } });
    const { container } = render(<ManualCard refresh={() => {}} />);
    await new Promise((r) => setTimeout(r, 20));
    expect(container.textContent).toBe("");
  });

  it("gives the ticket to copy or scan, and records the price the user got", async () => {
    const said: unknown[] = [];
    const refresh = vi.fn();
    const write = vi.fn(async () => {});
    vi.stubGlobal("navigator", { clipboard: { writeText: write } });
    mockFetch({ "/v1/manual": VIEW, "/v1/manual/tickets/t1:done": (b: unknown) => (said.push(b), { ...VIEW, tickets: [] }) });
    const { container } = render(<ManualCard refresh={refresh} />);
    const card = within(await screen.findByRole("region", { name: "Place this trade" }));
    expect(uncovered(container)).toEqual([]);
    fireEvent.click(card.getByRole("button", { name: /Copy/ }));
    await waitFor(() => expect(write).toHaveBeenCalledWith(VIEW.tickets[0].text));
    fireEvent.click(card.getByRole("button", { name: /QR/ }));
    expect((await screen.findByRole("img", { name: /QR code/ })).querySelector("svg")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Done" }));
    fireEvent.change(card.getByLabelText(/Price you got/), { target: { value: "2400.5" } });
    fireEvent.click(card.getByRole("button", { name: /I placed it/ }));
    await waitFor(() => expect(refresh).toHaveBeenCalled());
    expect(said).toEqual([{ price: "2400.5" }]);
    expect(screen.queryByRole("region", { name: "Place this trade" })).toBeNull();
  });

  it("asks, never assumes, when the price reached the stop", async () => {
    const said: unknown[] = [];
    mockFetch({ "/v1/manual": { ...VIEW, tickets: [] }, "/v1/manual/positions/p1:closed": (b: unknown) => (said.push(b), { __status: 409, error: { code: "conflict", message: "Check for a typing mistake." } }) });
    render(<ManualCard refresh={() => {}} />);
    const card = within(await screen.findByRole("region", { name: "Did this trade close?" }));
    expect((card.getByLabelText(/Price it closed at/) as HTMLInputElement).value).toBe("1.08");
    fireEvent.click(card.getByRole("button", { name: /Yes, it closed/ }));
    expect(await screen.findByText(/typing mistake/)).toBeTruthy();
    expect(said).toEqual([{ price: "1.08" }]);
  });
});
