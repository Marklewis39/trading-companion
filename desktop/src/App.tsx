import { AppWindow, Bell, BookOpen, EyeOff, Eye, FlaskConical, ListChecks, Maximize2, Minimize2, Moon, Settings, Sun } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { api, ApiError, openStream, type StreamMsg } from "./api";
import { KillSwitch } from "./components/KillSwitch";
import { MODE_LABEL, money, until } from "./format";
import { LearnProvider } from "./learn";
import { hideWindow, inShell, notify, openDashboard, setMiniWindow } from "./shell";
import { LearnTab } from "./tabs/LearnTab";
import { Onboarding } from "./tabs/Onboarding";
import { DEFAULT_FORM, PlanTab, type PlanForm } from "./tabs/PlanTab";
import { SettingsTab } from "./tabs/SettingsTab";
import { TradesTab } from "./tabs/TradesTab";
import { WatchTab } from "./tabs/WatchTab";
import type { OrderRow, PositionRow, Summary, WatchRow } from "./types";

type Tab = "plan" | "watch" | "trades" | "learn" | "settings";
const TABS: { id: Tab; label: string; icon: typeof Eye }[] = [
  { id: "plan", label: "Plan", icon: FlaskConical },
  { id: "watch", label: "Watch", icon: Eye },
  { id: "trades", label: "Trades", icon: ListChecks },
  { id: "learn", label: "Learn", icon: BookOpen },
  { id: "settings", label: "Settings", icon: Settings },
];

export function App({ hasToken, startError }: { hasToken: boolean; startError?: string }) {
  const [mini, setMiniState] = useState(false);
  const setMini = (on: boolean) => (setMiniState(on), void setMiniWindow(on));
  const [tab, setTab] = useState<Tab>("plan");
  const [theme, setTheme] = useState<"dark" | "light">(() => (localStorage.getItem("tc.theme") as "dark" | "light") ?? "dark");
  const [summary, setSummary] = useState<Summary | null>(null);
  const [watch, setWatch] = useState<WatchRow[] | null>(null);
  const [positions, setPositions] = useState<PositionRow[] | null>(null);
  const [approvals, setApprovals] = useState<OrderRow[]>([]);
  const [ticks, setTicks] = useState<Record<string, string>>({});
  const [streamUp, setStreamUp] = useState(false);
  const [toast, setToast] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [form, setForm] = useState<PlanForm>(DEFAULT_FORM);

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    localStorage.setItem("tc.theme", theme);
  }, [theme]);

  const refresh = useCallback(async () => {
    try {
      const [s, p, a] = await Promise.all([api<Summary>("/v1/summary"), api<PositionRow[]>("/v1/positions"), api<OrderRow[]>("/v1/approvals")]);
      setSummary(s);
      setPositions(p);
      setApprovals(a);
      setError(null);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "The trading core is not running");
    }
  }, []);

  useEffect(() => {
    if (!hasToken) return;
    void refresh();
    // again every minute: markets without a price are left out until they open, and trends change
    const markets = () => void api<WatchRow[]>("/v1/watchlist").then(setWatch, () => setWatch((w) => w ?? []));
    markets();
    const everyMinute = setInterval(markets, 60_000);
    const every = setInterval(() => void refresh(), 3000);
    const stop = openStream((m: StreamMsg) => {
      if (m.kind === "tick") setTicks((t) => ({ ...t, [String(m.data.symbol)]: String(m.data.bid) }));
      else if (m.kind !== "hello") {
        void refresh();
        if (m.kind === "alert") {
          const msg = `Alert: ${String(m.data.event).replaceAll("_", " ")}`;
          setToast(msg);
          void notify("Trading Companion", msg);
        }
        if (m.kind === "news") {
          const msg = String(m.data.text); // breaking news, unusual moves, stop warnings (throttled in core)
          setToast(msg);
          void notify("Trading Companion: news", msg);
        }
        if (m.kind === "approval_request") {
          setToast("A trade is waiting for your OK (Trades tab)");
          void notify("Trade waiting for your OK", "Open the companion panel: Trades tab");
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
      <div className="panel">
        <div className="card stack">
          <h1>{startError === "Starting the trading core…" ? "Starting…" : "Not connected"}</h1>
          <p>{startError ?? "Start the trading core, then open the link it prints."}</p>
        </div>
      </div>
    );
  }

  const pnl = Number(summary?.open_pnl ?? 0);
  const connected = Boolean(summary?.connected) && !error;
  const alerts = (summary?.alerts ?? 0) + (summary?.awaiting_approval ?? 0);

  const bar = (
    <div className="minibar" role="status" aria-label="Status" data-tauri-drag-region>
      <span className={`dot ${connected ? "dot-on" : "dot-off"}`} title={connected ? "Connected" : "Not connected"} aria-label={connected ? "Connected" : "Not connected"} />
      <span className={`badge mode-${summary?.mode ?? "paper"}`}>{MODE_LABEL[summary?.mode ?? "paper"] ?? summary?.mode}</span>
      <span className={`num ${pnl > 0 ? "gain" : pnl < 0 ? "loss" : ""}`} title="Open trades, total result">
        {money(summary?.open_pnl ?? 0, summary?.currency ?? "USD", true)}
      </span>
      {summary?.next_event && (
        <span className="small muted ellipsis" title={`${summary.next_event.currency} ${summary.next_event.title}`}>
          {summary.next_event.currency} news {until(summary.next_event.time_utc)}
        </span>
      )}
      <span className="spacer" />
      {alerts > 0 && (
        <button className="icon-btn alert" onClick={() => (setMini(false), setTab("trades"))} aria-label={`${alerts} alerts`}>
          <Bell size={18} /> <span className="num">{alerts}</span>
        </button>
      )}
      <button className="icon-btn" onClick={() => setMini(!mini)} aria-label={mini ? "Expand panel" : "Collapse to mini bar"}>
        {mini ? <Maximize2 size={18} /> : <Minimize2 size={18} />}
      </button>
      {inShell && (
        <button className="icon-btn" onClick={() => void hideWindow()} aria-label="Hide panel (Ctrl+Alt+J brings it back)" title="Hide (Ctrl+Alt+J)">
          <EyeOff size={18} />
        </button>
      )}
    </div>
  );

  if (mini) return <div className="mini-root">{bar}</div>;

  return (
    <div className="panel">
      <header className="header">
        {bar}
        <div className="header-row">
          <span className="muted small ellipsis" title={summary?.source?.label}>
            {summary?.source?.label ?? (summary?.venue === "live" ? "Real account" : "Paper account")} · {streamUp ? "live" : "reconnecting…"}
          </span>
          <span className="spacer" />
          <button className="icon-btn" onClick={() => setTheme(theme === "dark" ? "light" : "dark")} aria-label="Switch light or dark theme">
            {theme === "dark" ? <Sun size={18} /> : <Moon size={18} />}
          </button>
          <button className="icon-btn" onClick={() => void openDashboard()} aria-label="Open the full app" title="Open the full app (charts, ideas, journal)">
            <AppWindow size={18} />
          </button>
          <KillSwitch on={Boolean(summary?.kill_switch)} onDone={(m, bad) => (bad ? setError(m) : setToast(m), void refresh())} />
        </div>
      </header>

      {error && (
        <div className="note note-bad" role="alert">
          {error}
        </div>
      )}
      {summary?.kill_switch && <div className="note note-bad">Kill switch is on: no new trades until you review and reset it.</div>}
      {summary?.source?.error && <div className="note note-warn">{summary.source.error}. Using practice prices for now.</div>}

      <LearnProvider enabled={hasToken}>
      <main className="content">
        {summary?.setup_done === false && <Onboarding onDone={() => void refresh()} />}
        {summary?.setup_done !== false && tab === "plan" && <PlanTab form={form} setForm={setForm} onSent={(m) => (setToast(m), setTab("trades"), void refresh())} />}
        {summary?.setup_done !== false && tab === "watch" && <WatchTab rows={watch} ticks={ticks} onPlan={(s) => (setForm({ ...form, symbol: s.replace(/\.[a-z]+$/i, "") }), setTab("plan"))} />}
        {summary?.setup_done !== false && tab === "trades" && <TradesTab positions={positions} approvals={approvals} refresh={() => void refresh()} />}
        {summary?.setup_done !== false && tab === "learn" && <LearnTab />}
        {summary?.setup_done !== false && tab === "settings" && <SettingsTab onChanged={() => void refresh()} />}
      </main>
      </LearnProvider>

      <nav className="tabs" aria-label="Sections">
        {TABS.map((t) => {
          const Icon = t.icon;
          return (
            <button key={t.id} className={`tab ${tab === t.id ? "tab-on" : ""}`} onClick={() => setTab(t.id)} aria-current={tab === t.id ? "page" : undefined}>
              <Icon size={20} aria-hidden />
              <span>{t.label}</span>
              {t.id === "trades" && (summary?.open_positions ?? 0) + approvals.length > 0 && <span className="count num">{(summary?.open_positions ?? 0) + approvals.length}</span>}
            </button>
          );
        })}
      </nav>

      {toast && (
        <div className="toast" role="status">
          {toast}
        </div>
      )}

    </div>
  );
}
