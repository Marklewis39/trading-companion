import { Bitcoin, Check, ChevronLeft, ChevronRight, CircleDollarSign, Landmark, LineChart, MonitorSmartphone, ShieldCheck, TrendingUp } from "lucide-react";
import { useEffect, useState } from "react";
import { api, ApiError } from "../api";
import { ErrorNote, Help } from "../components/bits";
import { AlertsCard } from "../components/AlertsCard";
import { PlatformSetup } from "../components/PlatformSetup";
import { TradingPlanCard } from "../components/TradingPlanCard";
import { money } from "../format";
import { restartCore } from "../shell";
import type { SetupCheck, SetupInfo } from "../types";

type Step = "welcome" | "you" | "markets" | "connect" | "limits" | "plan" | "permissions" | "alerts" | "done";
const STEPS: Step[] = ["welcome", "you", "markets", "connect", "limits", "plan", "permissions", "alerts", "done"];

const MARKETS: { id: string; label: string; icon: typeof LineChart }[] = [
  { id: "gold", label: "Gold", icon: CircleDollarSign },
  { id: "forex", label: "Forex", icon: Landmark },
  { id: "indices", label: "Indices", icon: TrendingUp },
  { id: "crypto", label: "Crypto", icon: Bitcoin },
  { id: "stocks", label: "Stocks", icon: LineChart },
];

export const PERMISSIONS: { label: string; allows: string; never: string; state: "on" | "approve" | "locked" | "never" }[] = [
  { label: "Read market data", allows: "See prices and charts of the markets you watch.", never: "Share them with anyone.", state: "on" },
  { label: "Read your account", allows: "See balance, open trades and history to size trades and count risk.", never: "Send your account details anywhere.", state: "on" },
  { label: "Suggest trades", allows: "Show plans and ideas with their odds.", never: "Act on them by itself.", state: "on" },
  { label: "Trade with your approval", allows: "Place a trade after you press Approve.", never: "Skip the stop-loss or your risk limits.", state: "approve" },
  { label: "Trade automatically", allows: "Place trades within your limits without asking.", never: "Unlock before 30 days of paper results (or your typed override).", state: "locked" },
  { label: "Withdraw or move money", allows: "Nothing: this does not exist in the app.", never: "Withdraw, transfer or deposit. Ever.", state: "never" },
];

const pctText = (v: number) => `${v.toFixed(2).replace(/\.?0+$/, "")}%`;

export function Onboarding({ onDone }: { onDone: () => void }) {
  const [info, setInfo] = useState<SetupInfo | null>(null);
  const [step, setStep] = useState<Step>("welcome");
  const [error, setError] = useState<string | null>(null);
  const [restart, setRestart] = useState(false);
  const [busy, setBusy] = useState(false);
  const [limits, setLimits] = useState({ risk: 0.5, daily: 3, open: 5 });
  const [capital, setCapital] = useState("1000");
  const [check, setCheck] = useState<SetupCheck | null>(null);

  useEffect(() => {
    api<SetupInfo>("/v1/setup").then(setInfo, (e) => setError(e instanceof ApiError ? e.message : "The core is not reachable"));
    api<{ settings: { risk_per_trade: string; daily_loss_lock: string; max_open_positions: number } }>("/v1/settings").then(
      (s) => setLimits({ risk: Number(s.settings.risk_per_trade) * 100, daily: Number(s.settings.daily_loss_lock) * 100, open: s.settings.max_open_positions }),
      () => undefined,
    );
  }, []);

  const ob = info?.onboarding;
  const save = async (body: Record<string, unknown>) => {
    setError(null);
    try {
      const r = await api<{ onboarding: SetupInfo["onboarding"]; restart_needed: boolean }>("/v1/setup", { method: "PUT", body });
      setInfo((i) => (i ? { ...i, onboarding: r.onboarding } : i));
      if (r.restart_needed) setRestart(true);
      return true;
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not save");
      return false;
    }
  };

  const idx = STEPS.indexOf(step);
  const go = (d: 1 | -1) => setStep(STEPS[Math.min(STEPS.length - 1, Math.max(0, idx + d))]);

  const saveLimits = async () => {
    try {
      const s = await api<{ settings: Record<string, unknown> }>("/v1/settings");
      const body = { ...s.settings, risk_per_trade: String(limits.risk / 100), daily_loss_lock: String(limits.daily / 100), max_open_positions: limits.open };
      await api("/v1/settings", { method: "PUT", body: { settings: body } });
      return true;
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not save the limits");
      return false;
    }
  };

  const runCheck = async () => {
    try {
      setCheck(await api<SetupCheck>(`/v1/setup/check?capital=${encodeURIComponent(capital)}`));
    } catch {
      setCheck(null);
    }
  };

  const finish = async () => {
    setBusy(true);
    if (await save({ done: true })) {
      if (restart) await restartCore(); // the new price source needs the core to start again
      onDone();
    }
    setBusy(false);
  };

  if (!info || !ob) {
    return (
      <div className="card stack">
        <h1>Setting up</h1>
        <ErrorNote text={error} />
        {!error && <p className="muted">Loading…</p>}
      </div>
    );
  }

  const canNext =
    (step !== "welcome" || ob.risk_statement_accepted) &&
    (step !== "you" || (ob.experience !== null && ob.check_frequency !== null)) &&
    (step !== "limits" || ob.risk_capital_ok !== null);
  const loss = (Number(capital) || 0) * (limits.risk / 100);

  return (
    <div className="card stack onboarding" aria-label="First-time setup">
      <div className="muted small">
        Step {idx + 1} of {STEPS.length}
      </div>
      <ErrorNote text={error} />

      {step === "welcome" && (
        <>
          <h1>Welcome</h1>
          <p>This app helps you plan trades, see their odds and practise safely. It can place trades only in the ways you allow, always with a stop-loss and inside your limits.</p>
          <div className="note note-warn">
            <strong>Honest risk statement.</strong> Most retail traders of CFDs and leveraged products lose money. Becoming consistent usually takes 12–18 months. The app never promises monthly returns; claims like
            “5–10% a month” are not supported by evidence.
          </div>
          <label className="check">
            <input type="checkbox" checked={ob.risk_statement_accepted} onChange={(e) => void save({ risk_statement_accepted: e.target.checked })} /> I understand
          </label>
        </>
      )}

      {step === "you" && (
        <>
          <h1>About you</h1>
          <fieldset className="stack-s">
            <legend>How much trading experience do you have?</legend>
            {(
              [
                ["new", "New", "starts at 0.25% risk per trade"],
                ["some", "Some experience", "0.5% per trade"],
                ["experienced", "Experienced", "0.5% per trade"],
              ] as const
            ).map(([id, label, note]) => (
              <label key={id} className={`mode ${ob.experience === id ? "mode-on" : ""}`}>
                <input type="radio" name="exp" checked={ob.experience === id} onChange={() => void save({ experience: id })} />
                <span>
                  <strong>{label}</strong> <span className="muted small">{note}</span>
                </span>
              </label>
            ))}
          </fieldset>
          <fieldset className="stack-s">
            <legend>How often can you check the charts?</legend>
            {(
              [
                ["daily", "Once a day", "daily-chart trades"],
                ["few", "2–3 times a day", "4-hour charts"],
                ["often", "Many times a day", "1-hour charts"],
              ] as const
            ).map(([id, label, note]) => (
              <label key={id} className={`mode ${ob.check_frequency === id ? "mode-on" : ""}`}>
                <input type="radio" name="freq" checked={ob.check_frequency === id} onChange={() => void save({ check_frequency: id })} />
                <span>
                  <strong>{label}</strong> <span className="muted small">{note}</span>
                </span>
              </label>
            ))}
          </fieldset>
        </>
      )}

      {step === "markets" && (
        <>
          <h1>Markets you care about</h1>
          <p className="muted">The Watch tab follows these. You can trade any market later.</p>
          <div className="seg" role="group" aria-label="Markets">
            {MARKETS.map((m) => {
              const on = ob.markets.includes(m.id);
              const Icon = m.icon;
              return (
                <button key={m.id} className={`btn ${on ? "btn-primary" : ""}`} aria-pressed={on} onClick={() => void save({ markets: on ? ob.markets.filter((x) => x !== m.id) : [...ob.markets, m.id] })}>
                  <Icon size={16} aria-hidden /> {m.label}
                </button>
              );
            })}
          </div>
          {ob.markets.includes("stocks") && <p className="small muted">For US shares choose Alpaca as your platform.</p>}
        </>
      )}

      {step === "connect" && (
        <>
          <h1>Where prices come from</h1>
          <p className="muted">Start with a <strong>demo account</strong>: real prices, pretend money.</p>
          <label className={`mode ${ob.platform === "demo" ? "mode-on" : ""}`}>
            <input type="radio" name="platform" checked={ob.platform === "demo"} onChange={() => void save({ platform: "demo", mt5_terminal: null })} />
            <span>
              <strong>Practice prices only</strong> <span className="muted small">made-up prices, nothing to install</span>
            </span>
          </label>
          {info.terminals.map((t) => (
            <label key={t.path} className={`mode ${ob.platform === "mt5" && ob.mt5_terminal === t.path ? "mode-on" : ""}`}>
              <input type="radio" name="platform" checked={ob.platform === "mt5" && ob.mt5_terminal === t.path} onChange={() => void save({ platform: "mt5", mt5_terminal: t.path })} />
              <span>
                <MonitorSmartphone size={16} aria-hidden /> <strong>MetaTrader 5: {t.name}</strong>
                <span className="muted small"> found on this PC</span>
              </span>
            </label>
          ))}
          <PlatformSetup info={info} save={save} reload={() => api<SetupInfo>("/v1/setup").then(setInfo)} />
          {info.terminals.length === 0 && <p className="small muted">No MetaTrader 5 found on this PC. Install it from your broker, then run setup again from Settings.</p>}
          {ob.platform === "mt5" && (
            <ol className="small steps">
              <li>Open MetaTrader 5 and log in to your <strong>demo</strong> account (tick “Save password”).</li>
              <li>Leave MT5 open while you use the app. The app never asks for or stores your MT5 password.</li>
              <li>A real-money account is connected read-only: the app can practise on its prices but cannot trade it.</li>
            </ol>
          )}
          {info.source.error && <div className="note note-warn">{info.source.error}</div>}
        </>
      )}

      {step === "limits" && (
        <>
          <h1>Your limits</h1>
          <label>
            Risk per trade: {pctText(limits.risk)} <Help text="How much one losing trade may cost, as a share of your trading capital." />
            <input type="range" min={0.1} max={2} step={0.05} value={limits.risk} onChange={(e) => setLimits({ ...limits, risk: Number(e.target.value) })} />
          </label>
          <label>
            Your trading capital
            <input inputMode="decimal" value={capital} onChange={(e) => setCapital(e.target.value)} onBlur={() => void runCheck()} />
          </label>
          <div className="note">
            With {money(capital)} and {pctText(limits.risk)} risk, you’d lose about <strong>{money(loss)}</strong> per losing trade.
          </div>
          <label>
            Stop trading for the day after losing: {pctText(limits.daily)}
            <input type="range" min={1} max={10} step={0.5} value={limits.daily} onChange={(e) => setLimits({ ...limits, daily: Number(e.target.value) })} />
          </label>
          <label>
            Most open trades at once: {limits.open}
            <input type="range" min={1} max={10} step={1} value={limits.open} onChange={(e) => setLimits({ ...limits, open: Number(e.target.value) })} />
          </label>
          <p className="small muted">Lower limits apply at once; higher ones start 24 hours later, so nobody raises them on impulse.</p>
          <button className="btn" onClick={() => void runCheck()}>
            Check the smallest possible trades
          </button>
          {check && (
            <div className="stack-s">
              {check.hint && <div className="note note-warn">{check.hint}</div>}
              {check.markets
                .filter((m) => !m.ok)
                .map((m) => (
                  <div key={m.symbol} className="note note-warn small">
                    {m.symbol}: the smallest trade ({m.min_lots} lots) with a typical stop risks about {money(m.min_risk, check.currency)}, more than your {money(m.allowed_risk, check.currency)} limit.
                  </div>
                ))}
              {check.markets.length > 0 && check.markets.every((m) => m.ok) && <div className="note small">Your limit leaves room for the smallest trade on every market you watch.</div>}
            </div>
          )}
          <fieldset className="stack-s">
            <legend>Is this money you could lose entirely without affecting rent, food or emergencies?</legend>
            <label className={`mode ${ob.risk_capital_ok === true ? "mode-on" : ""}`}>
              <input type="radio" name="riskcap" checked={ob.risk_capital_ok === true} onChange={() => void save({ risk_capital_ok: true })} /> Yes
            </label>
            <label className={`mode ${ob.risk_capital_ok === false ? "mode-on" : ""}`}>
              <input type="radio" name="riskcap" checked={ob.risk_capital_ok === false} onChange={() => void save({ risk_capital_ok: false })} /> No, or not sure
            </label>
          </fieldset>
          {ob.risk_capital_ok === false && <div className="note">Then paper trading is the right place to start. Real-money trading stays locked until you change this answer.</div>}
        </>
      )}

      {step === "plan" && (
        <>
          <h1>Your trading plan (optional)</h1>
          <p className="muted">Decide your rules now, while you are calm. You can skip this and add a plan later in Settings.</p>
          <TradingPlanCard plan={ob.trading_plan} save={(trading_plan) => save({ trading_plan })} />
        </>
      )}

      {step === "permissions" && (
        <>
          <h1>What the app may do</h1>
          <p className="muted">You start in Paper mode: practice trades only. Change it any time in Settings.</p>
          <PermissionList />
        </>
      )}

      {step === "alerts" && (
        <>
          <h1>Alerts (optional)</h1>
          <p className="muted">Windows notifications are on. To get messages on your phone too, add a channel here or later in Settings.</p>
          <AlertsCard />
        </>
      )}

      {step === "done" && (
        <>
          <h1>
            <ShieldCheck size={22} aria-hidden /> You’re set
          </h1>
          <ul className="small steps">
            <li>
              <strong>Plan</strong>: say what you want to make and by when; the bot fills in the trade and shows its odds.
            </li>
            <li>
              <strong>Watch</strong>: your markets, their trend and the next news.
            </li>
            <li>
              <strong>Trades</strong>: open trades, approvals waiting for you.
            </li>
            <li>
              <strong>Stop all</strong> (top right) closes every trade and blocks new ones.
            </li>
          </ul>
          {restart && <p className="small muted">The app will restart its engine to switch to the price source you chose.</p>}
        </>
      )}

      <div className="actions">
        {idx > 0 && (
          <button className="btn btn-ghost" onClick={() => go(-1)}>
            <ChevronLeft size={16} aria-hidden /> Back
          </button>
        )}
        <span className="spacer" />
        {step !== "done" ? (
          <button
            className="btn btn-primary"
            disabled={!canNext}
            onClick={async () => {
              if (step === "limits" && !(await saveLimits())) return;
              go(1);
            }}
          >
            Next <ChevronRight size={16} aria-hidden />
          </button>
        ) : (
          <button className="btn btn-primary" disabled={busy} onClick={() => void finish()}>
            <Check size={16} aria-hidden /> Start
          </button>
        )}
      </div>
    </div>
  );
}

export function PermissionList() {
  const word = { on: "Allowed", approve: "Ask first", locked: "Locked", never: "Never" } as const;
  return (
    <ul className="perm-list">
      {PERMISSIONS.map((p) => (
        <li key={p.label} className={`perm perm-${p.state}`}>
          <div className="perm-head">
            <strong>{p.label}</strong>
            <span className={`badge perm-badge-${p.state}`}>{word[p.state]}</span>
          </div>
          <div className="small">
            <span className="muted">Allows:</span> {p.allows}
          </div>
          <div className="small">
            <span className="muted">Never:</span> {p.never}
          </div>
        </li>
      ))}
    </ul>
  );
}
