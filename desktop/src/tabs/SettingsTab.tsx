import { useEffect, useState } from "react";
import { api, ApiError } from "../api";
import { Dialog, ErrorNote, Help, Row } from "../components/bits";
import { AlertsCard } from "../components/AlertsCard";
import { AutopilotCard } from "../components/AutopilotCard";
import { ExtensionCard } from "../components/ExtensionCard";
import { GoLiveCard } from "../components/GoLiveCard";
import { NewsCard } from "../components/NewsCard";
import { SystemCard } from "../components/SystemCard";
import { WindowCard } from "../components/WindowCard";
import { PermissionList } from "./Onboarding";

const GO_LIVE_PHRASE = "I ACCEPT THE RISK";
const BEGINNER_EARLY_PHRASE = "I ACCEPT THE RISK BEFORE 14 DAYS"; // T30: beginners skipping the 14 paper days
const SKILLS = [
  ["new", "Beginner", "Plain-English explanations, fewer advanced details, 14 days of paper practice before real money."],
  ["some", "Intermediate", "All details, short explanations on tap."],
  ["experienced", "Experienced", "All details, explanations only when you tap a number."],
] as const;
import { money, pct } from "../format";
import { useLearn, type Skill } from "../learn";

interface Perms {
  state: { account: string; auto_paused: boolean };
  auto_unlocked: boolean;
  auto_lock_reason: string;
  real_money?: boolean;
  confirm_again?: boolean;
}

type Settings = Record<string, unknown> & { risk_per_trade: string; daily_loss_lock: string; max_open_positions: number };

const MODES: { id: string; label: string; text: string }[] = [
  { id: "paper", label: "Paper", text: "Practice only: trades go to the pretend account." },
  { id: "suggest", label: "Suggest", text: "Shows ideas. Never sends anything." },
  { id: "approve", label: "Approve", text: "Sends a trade only after you press Approve." },
  { id: "auto", label: "Auto", text: "Trades by itself within your limits. Unlocks when the list under 'Before real money' is done." },
];

export function SettingsTab({ onChanged }: { onChanged: () => void }) {
  const [perms, setPerms] = useState<Perms | null>(null);
  const [settings, setSettings] = useState<Settings | null>(null);
  const [accounts, setAccounts] = useState<Record<string, { balance: string; equity: string; currency: string }>>({});
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [autoAsk, setAutoAsk] = useState(false);
  const [phrase, setPhrase] = useState("");
  const [draft, setDraft] = useState({ risk: "", daily: "", open: "" });
  const [goLive, setGoLive] = useState<{ level: string; message: string } | null>(null);
  const [livePhrase, setLivePhrase] = useState("");
  const [resetAsk, setResetAsk] = useState(false);

  const load = async () => {
    try {
      const [p, s, a] = await Promise.all([
        api<Perms>("/v1/permissions"),
        api<{ settings: Settings }>("/v1/settings"),
        api<Record<string, { balance: string; equity: string; currency: string }>>("/v1/accounts"),
      ]);
      setPerms(p);
      setSettings(s.settings);
      setAccounts(a);
      setDraft({ risk: String(Number(s.settings.risk_per_trade) * 100), daily: String(Number(s.settings.daily_loss_lock) * 100), open: String(s.settings.max_open_positions) });
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "The core is not reachable");
    }
  };
  useEffect(() => {
    void load();
  }, []);

  const setMode = async (level: string, typed?: string, goLivePhrase?: string) => {
    setError(null);
    try {
      await api("/v1/permissions", { method: "PUT", body: { level, typed_phrase: typed, go_live_phrase: goLivePhrase } });
      setAutoAsk(false);
      setPhrase("");
      setGoLive(null);
      setLivePhrase("");
      onChanged();
      await load();
    } catch (e) {
      const msg = e instanceof ApiError ? e.message : "Could not change the mode";
      // real money: the core asks for the typed confirmation and says what it allows
      if (e instanceof ApiError && e.status === 409 && msg.includes(GO_LIVE_PHRASE) && !goLivePhrase) setGoLive({ level, message: msg });
      else setError(msg);
    }
  };

  const reset = async () => {
    setResetAsk(false);
    try {
      const r = await api<{ waiting_24h: Record<string, string> }>("/v1/setup/reset", { body: {} });
      const waiting = Object.keys(r.waiting_24h);
      setNote(waiting.length ? `Back to Paper mode. Default limits that allow more risk than yours start in 24 hours (${waiting.join(", ")}).` : "Back to Paper mode and default limits.");
      onChanged();
      await load();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not reset");
    }
  };

  const rerunSetup = async () => {
    try {
      await api("/v1/setup", { method: "PUT", body: { done: false } });
      onChanged();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not open setup");
    }
  };

  const saveLimits = async () => {
    if (!settings) return;
    setError(null);
    setNote(null);
    const body = { ...settings, risk_per_trade: String(Number(draft.risk) / 100), daily_loss_lock: String(Number(draft.daily) / 100), max_open_positions: Number(draft.open) };
    try {
      const r = await api<{ applied_now: string[]; waiting_24h: Record<string, string> }>("/v1/settings", { method: "PUT", body: { settings: body } });
      const waiting = Object.keys(r.waiting_24h);
      setNote(waiting.length ? `Saved. Riskier changes (${waiting.join(", ")}) start in 24 hours, so you can't raise limits on impulse.` : "Saved.");
      await load();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not save");
    }
  };

  return (
    <div className="stack">
      <ErrorNote text={error} />
      <section className="card stack-s" aria-label="Accounts">
        <h2>Accounts</h2>
        {Object.entries(accounts).map(([venue, a]) => (
          <Row key={venue} label={venue === "paper" ? "Paper (practice)" : "Platform account"}>
            {money(a.equity, a.currency)}
          </Row>
        ))}
      </section>

      <WindowCard />

      <section className="card stack-s" aria-label="What the bot may do">
        <h2>What the bot may do</h2>
        {perms?.state.auto_paused && (
          <div className="note note-warn stack-s">
            <p>Auto is paused: the app and the platform disagreed about open trades. Check your trades first.</p>
            <button className="btn" onClick={() => (perms.auto_unlocked ? void setMode("auto") : setAutoAsk(true))}>
              I checked them: resume Auto
            </button>
          </div>
        )}
        {perms?.confirm_again && (
          <div className="note note-warn stack-s">
            <p>A raised risk limit is now in force. The bot only practises until you confirm real-money trading again.</p>
            <button className="btn" onClick={() => void setMode(perms.state.account)}>
              Look at the limits and confirm
            </button>
          </div>
        )}
        <div role="radiogroup" aria-label="Mode" className="stack-s">
          {MODES.map((m) => (
            <label key={m.id} className={`mode ${perms?.state.account === m.id ? "mode-on" : ""}`}>
              <input
                type="radio"
                name="mode"
                checked={perms?.state.account === m.id}
                onChange={() => (m.id === "auto" && !perms?.auto_unlocked ? setAutoAsk(true) : void setMode(m.id))}
              />
              <span>
                <strong>{m.label}</strong>
                <span className="muted small"> {m.text}</span>
              </span>
            </label>
          ))}
        </div>
      </section>

      <AutopilotCard />

      <section className="card stack-s" aria-label="Permissions">
        <h2>Permissions</h2>
        <PermissionList />
      </section>

      {settings && (
        <section className="card stack-s" aria-label="Risk limits">
          <h2>Risk limits</h2>
          <label>
            Risk per trade (% of capital) <Help text="How much one losing trade may cost. 0.5–1% is common; the hard cap is 2%." />
            <input inputMode="decimal" value={draft.risk} onChange={(e) => setDraft({ ...draft, risk: e.target.value })} />
          </label>
          <label>
            Daily loss limit (%) <Help text="Trading stops for the day after losing this much." />
            <input inputMode="decimal" value={draft.daily} onChange={(e) => setDraft({ ...draft, daily: e.target.value })} />
          </label>
          <label>
            Most open trades at once
            <input inputMode="numeric" value={draft.open} onChange={(e) => setDraft({ ...draft, open: e.target.value })} />
          </label>
          <div className="muted small">Now: {pct(Number(settings.risk_per_trade), 2)} per trade, {pct(Number(settings.daily_loss_lock), 1)} per day.</div>
          {note && <div className="note">{note}</div>}
          <button className="btn btn-primary" onClick={() => void saveLimits()}>
            Save limits
          </button>
        </section>
      )}

      <GoLiveCard />

      <AlertsCard />

      <ExtensionCard />

      <LearningCard />

      <NewsCard />

      <SystemCard />

      <section className="card stack-s" aria-label="Setup">
        <h2>Setup</h2>
        <button className="btn" onClick={() => void rerunSetup()}>
          Run setup again (markets, price source, limits)
        </button>
        <button className="btn btn-danger-outline" onClick={() => setResetAsk(true)}>
          Reset to safe defaults
        </button>
      </section>

      {resetAsk && (
        <Dialog title="Reset to safe defaults?" onClose={() => setResetAsk(false)}>
          <p>The bot goes back to Paper mode (practice only) and the default risk limits. Open trades stay open.</p>
          <div className="actions">
            <button className="btn btn-primary" onClick={() => void reset()}>
              Reset
            </button>
            <button className="btn btn-ghost" onClick={() => setResetAsk(false)}>
              Cancel
            </button>
          </div>
        </Dialog>
      )}

      {goLive && (
        <Dialog title="Trade real money?" onClose={() => setGoLive(null)}>
          <p>{goLive.message}</p>
          <input value={livePhrase} onChange={(e) => setLivePhrase(e.target.value)} aria-label="Type the confirmation" autoFocus />
          <div className="actions">
            <button className="btn btn-danger" disabled={![GO_LIVE_PHRASE, BEGINNER_EARLY_PHRASE].includes(livePhrase.trim())} onClick={() => void setMode(goLive.level, undefined, livePhrase)}>
              Allow real trades
            </button>
            <button className="btn btn-ghost" onClick={() => setGoLive(null)}>
              Stay on paper
            </button>
          </div>
        </Dialog>
      )}

      {autoAsk && perms && (
        <Dialog title="Auto mode is locked" onClose={() => setAutoAsk(false)}>
          <p>{perms.auto_lock_reason}</p>
          {perms.real_money ? (
            <p>With real money there is no way around the list under "Before real money".</p>
          ) : (
            <>
              <p>
                To switch it on anyway, type <strong>I understand the risks</strong> below. The bot will then trade this account (not real money) without asking you.
              </p>
              <input value={phrase} onChange={(e) => setPhrase(e.target.value)} aria-label="Type the phrase" autoFocus />
            </>
          )}
          <div className="actions">
            {!perms.real_money && (
              <button className="btn btn-danger" disabled={phrase !== "I understand the risks"} onClick={() => void setMode("auto", phrase)}>
                Switch on Auto
              </button>
            )}
            <button className="btn btn-ghost" onClick={() => setAutoAsk(false)}>
              Keep it off
            </button>
          </div>
        </Dialog>
      )}
    </div>
  );
}

/** T30: skill level and "Explain like I'm new". Changing the level never raises a risk limit. */
function LearningCard() {
  const { skill, setSkill, plain, setPlain } = useLearn();
  const [error, setError] = useState<string | null>(null);
  const choose = async (exp: string, label: Skill) => {
    setError(null);
    try {
      await api("/v1/setup", { method: "PUT", body: { experience: exp } });
      setSkill(label);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not save");
    }
  };
  return (
    <section className="card stack-s" aria-label="Learning">
      <h2>Learning</h2>
      <label>
        Your level
        <select value={SKILLS.find((x) => x[1] === skill)?.[0] ?? ""} onChange={(e) => {
          const s = SKILLS.find((x) => x[0] === e.target.value);
          if (s) void choose(s[0], s[1]);
        }}>
          <option value="" disabled>Choose…</option>
          {SKILLS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
        </select>
      </label>
      <p className="muted small">{SKILLS.find((x) => x[1] === skill)?.[2] ?? "Sets how much is explained."} Changing your level never raises your risk limits.</p>
      <label className="check">
        <input type="checkbox" checked={plain} onChange={(e) => setPlain(e.target.checked)} /> Explain like I'm new (plain sentences instead of jargon)
      </label>
      <ErrorNote text={error} />
    </section>
  );
}
