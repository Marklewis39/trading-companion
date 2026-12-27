// T22: the full dashboard window. A sidebar of screens, the kill switch in the header on every screen, and the
// same live data as the companion panel (polling every 3 s plus the event stream). It shows the true broker state:
// nothing is updated optimistically after an order.
import {
  BookOpen, ChartCandlestick, Eye, FlaskConical, House, Lightbulb, ListChecks, Moon, NotebookPen, Settings, ShieldCheck, Sun, Users,
} from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { api, ApiError, openStream, type StreamMsg } from "../api";
import { KillSwitch } from "../components/KillSwitch";
import { MODE_LABEL, money, until } from "../format";
import { LearnProvider, Term } from "../learn";
import { notify } from "../shell";
import { GoalPlanner } from "../tabs/GoalPlanner";
import { LearnTab, StrategyLibrary } from "../tabs/LearnTab";
import { Onboarding } from "../tabs/Onboarding";
import { DEFAULT_FORM, PlanTab, type PlanForm } from "../tabs/PlanTab";
import { SettingsTab } from "../tabs/SettingsTab";
import { TradesTab } from "../tabs/TradesTab";
import type { HomeData, Idea, OrderRow, PositionRow, Summary, WatchRow } from "../types";
import { ChartView, type FocusLine, type LiveTick, type Replay } from "./ChartView";
import { CopyTrading } from "./CopyTrading";
import { Home } from "./Home";
import { Ideas } from "./Ideas";
import { Journal } from "./Journal";
import { Markets } from "./Markets";

export type Screen = "home" | "markets" | "chart" | "ideas" | "planner" | "positions" | "strategies" | "journal" | "learn" | "copy" | "settings";

export const SCREENS: { id: Screen; label: string; icon: typeof House }[] = [
  { id: "home", label: "Home", icon: House },
  { id: "markets", label: "Markets", icon: Eye },
  { id: "chart", label: "Chart", icon: ChartCandlestick },
  { id: "ideas", label: "Ideas", icon: Lightbulb },
  { id: "planner", label: "Planner", icon: FlaskConical },
  { id: "positions", label: "Positions & orders", icon: ListChecks },
  { id: "strategies", label: "Strategies", icon: ShieldCheck },
  { id: "journal", label: "Journal", icon: NotebookPen },
  { id: "learn", label: "Learn", icon: BookOpen },
  { id: "copy", label: "Copy trading", icon: Users },
  { id: "settings", label: "Settings", icon: Settings },
];

function OpenOrders() {
  const [orders, setOrders] = useState<{ client_order_id: string; state: string; intent: { symbol: string; side: string; lots: string; order_type?: string; price?: string | null } }[] | null>(null);
  useEffect(() => {
    api<typeof orders>("/v1/orders?open_only=true").then(setOrders, () => setOrders([]));
  }, []);
  if (!orders || orders.length === 0) return null;
  return (
    <section className="card stack-s" aria-label="Pending orders">
      <h2>Pending orders</h2>
      <ul className="reasons">
        {orders.map((o) => (
          <li key={o.client_order_id}>
            {o.intent.side.toUpperCase()} <Term k="lots">{o.intent.lots} lots</Term> {o.intent.symbol} · {o.state.replaceAll("_", " ")}
            {o.intent.price && <> at <Term k="entry">{o.intent.price}</Term></>}
          </li>
        ))}
      </ul>
    </section>
  );
}

export function Dashboard({ hasToken, startError }: { hasToken: boolean; startError?: string }) {
  const [screen, setScreenState] = useState<Screen>(() => (localStorage.getItem("tc.screen") as Screen) ?? "home");
  const setScreen = (s: Screen) => (setScreenState(s), localStorage.setItem("tc.screen", s));
  const [theme, setTheme] = useState<"dark" | "light">(() => (localStorage.getItem("tc.theme") as "dark" | "light") ?? "dark");
  const [summary, setSummary] = useState<Summary | null>(null);
  const [home, setHome] = useState<HomeData | null>(null);
  const [watch, setWatch] = useState<WatchRow[] | null>(null);
  const [positions, setPositions] = useState<PositionRow[] | null>(null);
  const [approvals, setApprovals] = useState<OrderRow[]>([]);
  const [ticks, setTicks] = useState<Record<string, string>>({});
  const [live, setLive] = useState<Record<string, LiveTick>>({});
  const [streamUp, setStreamUp] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [toast, setToast] = useState<string | null>(null);
  const [market, setMarket] = useState<string | null>(null);
  const [chartSym, setChartSym] = useState("XAUUSD");
  const [focus, setFocus] = useState<{ lines: FocusLine[]; title: string; replay: Replay } | undefined>(undefined);
  const [form, setForm] = useState<PlanForm>(DEFAULT_FORM);
  const [runKey, setRunKey] = useState(0);

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    localStorage.setItem("tc.theme", theme);
  }, [theme]);

  const refresh = useCallback(async () => {
    try {
      const [s, p, a, h] = await Promise.all([api<Summary>("/v1/summary"), api<PositionRow[]>("/v1/positions"), api<OrderRow[]>("/v1/approvals"), api<HomeData>("/v1/home")]);
      setSummary(s);
      setPositions(p);
      setApprovals(a);
      setHome(h);
      setError(null);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "The trading core is not running");
    }
  }, []);

  useEffect(() => {
    if (!hasToken) return;
    void refresh();
    // again every minute: markets without a price are left out until they open, and trends change
    const markets = (first = false) => void api<WatchRow[]>("/v1/watchlist").then(
      (w) => (setWatch(w), first && w[0] && setChartSym((c) => (w.some((x) => x.symbol === c) ? c : w[0].symbol))),
      () => setWatch((w) => w ?? []),
    );
    markets(true);
    const everyMinute = setInterval(markets, 60_000);
    const every = setInterval(() => void refresh(), 3000);
    const stop = openStream((m: StreamMsg) => {
      if (m.kind === "tick") {
        const s = String(m.data.symbol), bid = String(m.data.bid);
        setTicks((t) => ({ ...t, [s]: bid }));
        if (m.data.ts) setLive((t) => ({ ...t, [s]: { bid: Number(bid), at: Date.parse(String(m.data.ts)) / 1000 } }));
      }
      else if (m.kind !== "hello") {
        void refresh();
        if (m.kind === "alert") setToast(`Alert: ${String(m.data.event).replaceAll("_", " ")}`);
        if (m.kind === "news") setToast(String(m.data.text));
        if (m.kind === "approval_request") {
          setToast("A trade is waiting for your OK (Positions & orders)");
          void notify("Trade waiting for your OK", "Open Trading Companion: Positions & orders");
        }
      }
    }, setStreamUp);
    return () => (clearInterval(every), clearInterval(everyMinute), stop());
  }, [hasToken, refresh]);

  useEffect(() => {
    if (!toast) return;
    const t = setTimeout(() => setToast(null), 6000);
    return () => clearTimeout(t);
  }, [toast]);

  if (!hasToken) {
    return (
      <div className="dash-empty">
        <div className="card stack">
          <h1>{startError === "Starting the trading core…" ? "Starting…" : "Not connected"}</h1>
          <p>{startError ?? "Start the trading core, then open the link it prints."}</p>
        </div>
      </div>
    );
  }

  const pnl = Number(summary?.open_pnl ?? 0);
  const connected = Boolean(summary?.connected) && !error;
  const ccy = summary?.currency ?? "USD";
  const symbols = (watch ?? []).map((w) => w.symbol);
  const waiting = approvals.length;

  const simulate = (i: Idea) => {
    const acct = home?.accounts.find((a) => a.venue === "live") ?? home?.accounts[0];
    // time limit to match the idea's chart: a 1-hour idea needs days, not minutes, to play out
    const limit: Record<string, Pick<PlanForm, "amount" | "unit">> = { M15: { amount: "8", unit: "hours" }, H1: { amount: "2", unit: "days" },
      H4: { amount: "5", unit: "days" }, D1: { amount: "20", unit: "days" } };
    setForm({ ...form, ...(limit[i.timeframe] ?? {}), symbol: i.symbol, direction: i.side, stop: i.ticket.stop, target: i.ticket.target, idea: i.name,
      capital: acct ? String(Math.floor(Number(acct.equity))) : form.capital });
    setRunKey((k) => k + 1);
    setScreen("planner");
  };

  const body = (() => {
    if (summary?.setup_done === false) return <Onboarding onDone={() => void refresh()} />;
    switch (screen) {
      case "home":
        return <Home home={home} watch={watch} onMarket={(s) => (setMarket(s), setScreen("markets"))} />;
      case "markets":
        return <Markets rows={watch} ticks={ticks} selected={market} onSelect={setMarket} onChart={(s) => (setChartSym(s), setFocus(undefined), setScreen("chart"))}
          onPlan={(s) => (setForm({ ...DEFAULT_FORM, symbol: s.replace(/\.[a-z]+$/i, "") }), setScreen("planner"))} />;
      case "chart":
        return <ChartView symbols={symbols} symbol={chartSym} onSymbol={(s) => (setChartSym(s), setFocus(undefined))} focus={focus?.lines} title={focus?.title} replay={focus?.replay} tick={live[chartSym]} />;
      case "ideas":
        return <Ideas onSimulate={simulate} />;
      case "planner":
        return (
          <div className="dash-two">
            <PlanTab form={form} setForm={setForm} autoRun={runKey} onSent={(m) => (setToast(m), setScreen("positions"), void refresh())} />
            <GoalPlanner />
          </div>
        );
      case "positions":
        return (
          <div className="stack">
            <TradesTab positions={positions} approvals={approvals} refresh={() => void refresh()} />
            <OpenOrders />
          </div>
        );
      case "strategies":
        return <StrategyLibrary />;
      case "journal":
        return <Journal currency={ccy} onReplay={(s, lines, title, replay) => (setChartSym(s), setFocus({ lines, title, replay }), setScreen("chart"))} />;
      case "learn":
        return <LearnTab withTools={false} />;
      case "copy":
        return <CopyTrading />;
      case "settings":
        return <SettingsTab onChanged={() => void refresh()} />;
    }
  })();

  return (
    <LearnProvider enabled={hasToken}>
      <div className="dash">
        <header className="dash-header" role="banner">
          <strong className="brand">Trading Companion</strong>
          <span className={`dot ${connected ? "dot-on" : "dot-off"}`} aria-label={connected ? "Connected" : "Not connected"} title={connected ? "Connected" : "Not connected"} />
          <span className="muted small">{summary?.source?.label ?? (summary?.venue === "live" ? "Real account" : "Paper account")} · {streamUp ? "live" : "reconnecting…"}</span>
          <span className={`badge mode-${summary?.mode ?? "paper"}`}>{MODE_LABEL[summary?.mode ?? "paper"] ?? summary?.mode}</span>
          <span className="small">
            Open trades:{" "}
            <Term k="pnl" className={`num ${pnl > 0 ? "gain" : pnl < 0 ? "loss" : ""}`}>
              {money(summary?.open_pnl ?? 0, ccy, true)}
            </Term>
          </span>
          {summary?.next_event && (
            <span className="small muted">
              {summary.next_event.currency} <Term k="news_event">{summary.next_event.title}</Term> <Term k="time">{until(summary.next_event.time_utc)}</Term>
            </span>
          )}
          <span className="spacer" />
          <button className="icon-btn" onClick={() => setTheme(theme === "dark" ? "light" : "dark")} aria-label="Switch light or dark theme">
            {theme === "dark" ? <Sun size={18} /> : <Moon size={18} />}
          </button>
          <KillSwitch big on={Boolean(summary?.kill_switch)} onDone={(m, bad) => (bad ? setError(m) : setToast(m), void refresh())} />
        </header>
        <nav className="dash-nav" aria-label="Screens">
          {SCREENS.map((s) => {
            const Icon = s.icon;
            return (
              <button key={s.id} className={`nav-item ${screen === s.id ? "on" : ""}`} onClick={() => setScreen(s.id)} aria-current={screen === s.id ? "page" : undefined}>
                <Icon size={18} aria-hidden /> <span>{s.label}</span>
                {s.id === "positions" && waiting > 0 && <span className="count num" aria-label={`${waiting} waiting for your OK`}>{waiting}</span>}
              </button>
            );
          })}
        </nav>
        <main className="dash-main">
          {error && (
            <div className="note note-bad" role="alert">
              {error}
            </div>
          )}
          {summary?.kill_switch && <div className="note note-bad">Kill switch is on: no new trades until you review and reset it.</div>}
          {summary?.source?.error && <div className="note note-warn">{summary.source.error}. Using practice prices for now.</div>}
          <h1 className="screen-title">{SCREENS.find((s) => s.id === screen)?.label}</h1>
          {body}
        </main>
        {toast && (
          <div className="toast" role="status">
            {toast}
          </div>
        )}
      </div>
    </LearnProvider>
  );
}
