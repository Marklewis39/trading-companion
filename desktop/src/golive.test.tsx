import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AlertsCard, linkFor } from "./components/AlertsCard";
import { AutopilotCard } from "./components/AutopilotCard";
import { GoLiveCard } from "./components/GoLiveCard";
import { KillSwitch } from "./components/KillSwitch";
import { SettingsTab } from "./tabs/SettingsTab";
import { mockFetch } from "./test-utils";

afterEach(() => (cleanup(), vi.unstubAllGlobals()));

const ITEMS = ["approved", "paper", "demo_test", "limits", "kill_switch", "phone"].map((id) => ({ id, name: `item ${id}`, done: false, detail: `detail ${id}` }));
const VIEW = { items: ITEMS, ready: false, real_money: false, demo: true, broker: "HFM", afterwards: ["Small first."], shadow: null };

describe("Before real money (T26)", () => {
  it("places demo orders only after a confirmation and ticks the item", async () => {
    const sent: unknown[] = [];
    const done = { ...VIEW, items: ITEMS.map((i) => ({ ...i, done: i.id === "demo_test" })), steps: ["a trade was filled"] };
    mockFetch({ "/v1/golive/test-broker": (b: unknown) => (sent.push(b), done), "/v1/golive": VIEW });
    render(<GoLiveCard />);
    expect((await screen.findByText(/lines are still open/)).textContent).toContain("6");
    fireEvent.click(screen.getByText("Test this broker"));
    expect(sent).toHaveLength(0);
    fireEvent.click(screen.getByText("Run the test"));
    await screen.findByText(/a trade was filled/);
    expect(sent).toEqual([{ symbol: "EURUSD" }]);
    expect(screen.getAllByLabelText("Done")).toHaveLength(1);
  });

  it("offers no broker test on a real account", async () => {
    mockFetch({ "/v1/golive": { ...VIEW, demo: false, real_money: true } });
    render(<GoLiveCard />);
    await screen.findByText("item demo_test");
    expect(screen.queryByText("Test this broker")).toBeNull();
  });
});

describe("A raised risk limit", () => {
  it("asks for the real-money confirmation again, although the mode is already chosen", async () => {
    const sent: { level: string; go_live_phrase?: string }[] = [];
    mockFetch({
      "/v1/permissions": (b: unknown) =>
        b
          ? (sent.push(b as { level: string }), { __status: 409, error: { code: "conflict", message: 'Up to 1.00% per trade. To confirm, type exactly: "I ACCEPT THE RISK"' } })
          : { state: { account: "approve", auto_paused: false }, auto_unlocked: false, auto_lock_reason: "", real_money: true, confirm_again: true },
      "/v1/settings": { settings: { risk_per_trade: "0.01", daily_loss_lock: "0.03", max_open_positions: 5 }, pending: {} },
      "/v1/accounts": {},
    });
    render(<SettingsTab onChanged={() => {}} />);
    fireEvent.click(await screen.findByText("Look at the limits and confirm"));
    expect(await screen.findByText(/1.00% per trade/)).toBeTruthy();
    expect(sent.map((s) => s.level)).toEqual(["approve"]);
  });
});

describe("Phone alerts", () => {
  it("stores the link write-only, sends a code and confirms it", async () => {
    let view = { channels: [] as { id: string; label: string }[], confirmed: false, quiet_start: null, quiet_end: null, tz: "UTC", held: 0 };
    const stored: unknown[] = [];
    mockFetch({
      "/v1/credentials": (b: unknown) => (stored.push(b), (view = { ...view, channels: [{ id: "c1", label: "ntfy" }] }), {}),
      "/v1/alerts/test": { sent: true },
      "/v1/alerts/confirm": (b: unknown) => ((b as { code: string }).code === "123456" ? (view = { ...view, confirmed: true }) : { __status: 409, error: { code: "conflict", message: "That is not the code" } }),
      "/v1/alerts": () => view,
    });
    render(<AlertsCard />);
    fireEvent.change(await screen.findByLabelText("Topic name"), { target: { value: "my secret topic" } });
    fireEvent.click(screen.getByText("Add and send a code"));
    await screen.findByText(/We sent a code/);
    expect(stored).toEqual([expect.objectContaining({ kind: "notify_url", value: "ntfy://my%20secret%20topic" })]);
    expect((screen.getByLabelText("Topic name") as HTMLInputElement).value).toBe("");
    fireEvent.change(screen.getByLabelText("Code from the message"), { target: { value: "999999" } });
    fireEvent.click(screen.getByText("Confirm"));
    await screen.findByText("That is not the code");
    fireEvent.change(screen.getByLabelText("Code from the message"), { target: { value: "123456" } });
    fireEvent.click(screen.getByText("Confirm"));
    await screen.findByText("Messages reach your phone.");
  });

  it("builds the Telegram link", () => expect(linkFor("telegram", " 12:ab ", " 77 ")).toBe("tgram://12:ab/77"));
});

describe("Strategies that run by themselves", () => {
  it("offers only the strategy's own candle lengths and says what is practice only", async () => {
    const sent: unknown[] = [];
    const base = { running: [], choices: [{ id: "s1_turtle", name: "Turtle", timeframes: ["D1"], markets: [] }] };
    const job = { key: "k", strategy: "s1_turtle", name: "Turtle", symbol: "XAUUSD", timeframe: "D1", approved: false, last: "no signal." };
    mockFetch({ "/v1/autopilot": (b: unknown) => (b ? (sent.push(b), { ...base, running: [job] }) : base) });
    render(<AutopilotCard />);
    fireEvent.change(await screen.findByLabelText("Strategy"), { target: { value: "s1_turtle" } });
    const tf = screen.getByLabelText("Candle length") as HTMLSelectElement;
    expect([...tf.options].map((o) => o.value)).toEqual(["", "D1"]);
    fireEvent.change(tf, { target: { value: "D1" } });
    fireEvent.click(screen.getByText("Run this strategy"));
    await screen.findByText(/Practice only: not approved yet/);
    expect(sent).toEqual([{ strategy: "s1_turtle", symbol: "XAUUSD", timeframe: "D1" }]);
  });
});

describe("Demo account switch", () => {
  it("is off until ticked and says what is still missing", async () => {
    const sent: unknown[] = [];
    const at = (on: boolean, mode: string) => ({ running: [], choices: [], demo: { on, available: true, mode } });
    mockFetch({ "/v1/autopilot:demo": (b: unknown) => (sent.push(b), at(true, "paper")), "/v1/autopilot": at(false, "paper") });
    render(<AutopilotCard />);
    const box = (await screen.findByLabelText(/trade my demo account/)) as HTMLInputElement;
    expect(box.checked).toBe(false);
    fireEvent.click(box);
    await screen.findByText(/still go to the practice account/);
    expect(sent).toEqual([{ on: true }]);
  });

  it("is not offered without a demo account", async () => {
    mockFetch({ "/v1/autopilot": { running: [], choices: [], demo: { on: false, available: false, mode: "paper" } } });
    render(<AutopilotCard />);
    await screen.findByText("None is running.");
    expect(screen.queryByLabelText(/trade my demo account/)).toBeNull();
  });
});

describe("Kill switch", () => {
  it("leads back to trading only after a review", async () => {
    const sent: unknown[] = [];
    mockFetch({ "/v1/trading:resume": (b: unknown) => (sent.push(b), {}) });
    const done = vi.fn();
    render(<KillSwitch on onDone={done} />);
    fireEvent.click(screen.getByText("Stopped"));
    expect(sent).toHaveLength(0);
    fireEvent.click(screen.getByText("I reviewed it: allow new trades"));
    await waitFor(() => expect(done).toHaveBeenCalledWith("Trading is allowed again"));
    expect(sent).toEqual([{ reviewed: true }]);
  });
});
