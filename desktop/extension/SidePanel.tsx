// T24: the side panel beside a chart website. It shows what the app on this PC thinks of the market on the screen.
// It never clicks, types or reads inside a website: the market's name comes from the tab's address and title.
import { useCallback, useEffect, useState, type ReactNode } from "react";
import { api, ApiError, openStream } from "../src/api";
import { Empty, ErrorNote } from "../src/components/bits";
import { KillSwitch } from "../src/components/KillSwitch";
import { MarketReading } from "../src/dashboard/Markets";
import { MODE_LABEL, money } from "../src/format";
import { LearnProvider, marketName, Term } from "../src/learn";
import { DEFAULT_FORM, PlanTab, type PlanForm } from "../src/tabs/PlanTab";
import { Approvals } from "../src/tabs/TradesTab";
import type { MarketDetail, OrderRow, PositionRow, Summary, WatchRow } from "../src/types";
import { chromeApi } from "./chrome";
import { findApp, forgetKey, loadKey, saveKey } from "./connection";
import { detect, SITES } from "./symbols";

type State = "looking" | "closed" | "unpaired" | "ready";
const RETRY_MS = 5000;
const ORIGINS = SITES.map((s) => s.origin);
const say = (e: unknown) => (e instanceof ApiError ? e.message : "The app is not running");

export function SidePanel() {
  const [state, setState] = useState<State>("looking");

  const connect = useCallback(async () => {
    if (!(await findApp())) return setState("closed");
    if (!(await loadKey())) return setState("unpaired");
    try {
      await api("/v1/health");
      setState("ready");
    } catch (e) {
      // 401 or 403: this browser was disconnected in the app
      if (!(e instanceof ApiError && (e.status === 401 || e.status === 403))) return setState("closed");
      await forgetKey();
      setState("unpaired");
    }
  }, []);

  useEffect(() => {
    if (state === "looking") void connect();
    if (state !== "closed") return;
    const t = setInterval(() => void connect(), RETRY_MS);
    return () => clearInterval(t);
  }, [state, connect]);

  const lost = useCallback(() => setState("looking"), []);
  if (state === "looking") return <Frame><Empty>Looking for the app…</Empty></Frame>;
  if (state === "unpaired") return <Frame><Pair onDone={() => setState("ready")} /></Frame>;
  if (state === "ready")
    return (
      <LearnProvider>
        <Beside onLost={lost} />
      </LearnProvider>
    );
  return (
    <Frame>
      <section className="card stack-s">
        <h1>Start the app</h1>
        <p>Trading Companion is not running on this PC. Start it, and this panel connects by itself.</p>
      </section>
    </Frame>
  );
}

function Frame({ children }: { children: ReactNode }) {
  return (
    <div className="panel">
      <main className="content">{children}</main>
    </div>
  );
}

function Pair({ onDone }: { onDone: () => void }) {
  const [code, setCode] = useState("");
  const [error, setError] = useState<string | null>(null);
  const send = async () => {
    setError(null);
    try {
      const r = await api<{ token: string }>("/v1/pairing/complete", { body: { extension_id: chromeApi.runtime.id, code: code.trim() } });
      await saveKey(r.token);
      onDone();
    } catch (e) {
      setError(e instanceof ApiError && e.code === "bad_origin" ? "Press Connect the browser in the app first: it shows a code." : say(e));
    }
  };
  return (
    <form className="card stack-s" onSubmit={(e) => (e.preventDefault(), void send())}>
      <h1>Connect to your app</h1>
      <p>In the app, open Settings, find Browser extension and press Connect the browser. Type the code it shows.</p>
      <label>
        Code
        <input inputMode="numeric" autoComplete="off" maxLength={6} value={code} onChange={(e) => setCode(e.target.value)} autoFocus />
      </label>
      <button className="btn btn-primary" type="submit" disabled={!/^\d{6}$/.test(code.trim())}>
        Connect
      </button>
      <ErrorNote text={error} />
    </form>
  );
}

/** The market of the tab in front, for the sites the user allowed. */
function useTabSymbol(): { found: string | null; allowed: boolean | null; allow: () => void } {
  const [found, setFound] = useState<string | null>(null);
  const [allowed, setAllowed] = useState<boolean | null>(null);
  const look = useCallback(async () => {
    const [tab] = await chromeApi.tabs.query({ active: true, currentWindow: true });
    const s = detect(tab?.url, tab?.title);
    if (s) setFound(s); // a tab without a market keeps the last one
  }, []);
  useEffect(() => {
    void Promise.all(ORIGINS.map((o) => chromeApi.permissions.contains({ origins: [o] }))).then((r) => setAllowed(r.some(Boolean)));
    void look();
    const on = () => void look();
    chromeApi.tabs.onActivated.addListener(on);
    chromeApi.tabs.onUpdated.addListener(on);
    return () => (chromeApi.tabs.onActivated.removeListener(on), chromeApi.tabs.onUpdated.removeListener(on));
  }, [look]);
  const allow = () => void chromeApi.permissions.request({ origins: ORIGINS }).then((ok) => (setAllowed(ok), ok && void look()));
  return { found, allowed, allow };
}

function Beside({ onLost }: { onLost: () => void }) {
  const tab = useTabSymbol();
  const [picked, setPicked] = useState<string | null>(null);
  const [watch, setWatch] = useState<WatchRow[]>([]);
  const [summary, setSummary] = useState<Summary | null>(null);
  const [positions, setPositions] = useState<PositionRow[]>([]);
  const [approvals, setApprovals] = useState<OrderRow[]>([]);
  const [detail, setDetail] = useState<MarketDetail | null>(null);
  const [form, setForm] = useState<PlanForm>(DEFAULT_FORM);
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const symbol = picked ?? tab.found ?? watch[0]?.symbol ?? null;

  useEffect(() => setPicked(null), [tab.found]); // a new chart on the website wins over what was picked here

  const refresh = useCallback(async () => {
    try {
      const [s, p, a] = await Promise.all([api<Summary>("/v1/summary"), api<PositionRow[]>("/v1/positions"), api<OrderRow[]>("/v1/approvals")]);
      setSummary(s);
      setPositions(p);
      setApprovals(a);
    } catch {
      onLost();
    }
  }, [onLost]);

  useEffect(() => {
    void refresh();
    api<WatchRow[]>("/v1/watchlist").then(setWatch, () => setWatch([]));
    const every = setInterval(() => void refresh(), 5000);
    const stop = openStream((m) => m.kind !== "tick" && m.kind !== "hello" && void refresh(), () => undefined);
    return () => (clearInterval(every), stop());
  }, [refresh]);

  useEffect(() => {
    if (!symbol) return;
    let current = true;
    setDetail(null);
    setError(null);
    setForm((f) => ({ ...f, symbol }));
    const load = () =>
      api<MarketDetail>(`/v1/markets/${encodeURIComponent(symbol)}`).then(
        (d) => current && (setDetail(d), setError(null)),
        (e) => current && setError(say(e)),
      );
    void load();
    const t = setInterval(() => void load(), 60_000);
    return () => ((current = false), clearInterval(t));
  }, [symbol]);

  const act = async (path: string) => {
    try {
      const r = await api<{ state?: string; reasons?: string[] }>(path, { body: {} });
      setNote(r.state === "rejected" ? `Refused: ${(r.reasons ?? []).join("; ")}` : null);
    } catch (e) {
      setNote(say(e));
    }
    void refresh();
  };

  const names = [...new Set([symbol, ...watch.map((w) => w.symbol)].filter((s): s is string => Boolean(s)))];
  return (
    <div className="panel">
      <header className="header">
        <div className="header-row">
          <span className={`badge mode-${summary?.mode ?? "paper"}`}>{MODE_LABEL[summary?.mode ?? "paper"] ?? summary?.mode}</span>
          <Term k="pnl" className="num">{money(summary?.open_pnl ?? 0, summary?.currency ?? "USD", true)}</Term>
          <span className="spacer" />
          <KillSwitch on={Boolean(summary?.kill_switch)} canResume={false} onDone={(m) => (setNote(m), void refresh())} />
        </div>
      </header>
      <main className="content stack">
        <ErrorNote text={note} />
        <Approvals items={approvals} act={act} />
        {tab.allowed === false && (
          <section className="card stack-s" aria-label="Follow my charts">
            <p>Let this panel follow your charts on {SITES.map((s) => s.name).join(", ")}? It reads only the address and title of the tab.</p>
            <button className="btn" onClick={tab.allow}>
              Follow my charts
            </button>
          </section>
        )}
        <label>
          Market
          <select value={symbol ?? ""} onChange={(e) => setPicked(e.target.value)}>
            {names.map((n) => (
              <option key={n} value={n}>{n}</option>
            ))}
          </select>
        </label>
        <section className="card stack" aria-label={symbol ? `${symbol} analysis` : "Analysis"}>
          <ErrorNote text={error} />
          {!detail && !error && <Empty>Reading the market…</Empty>}
          {detail && (
            <>
              <h1>
                {detail.symbol} <span className="muted small">{marketName(detail.symbol)}</span>
              </h1>
              <MarketReading detail={detail} />
            </>
          )}
        </section>
        <section className="card stack-s" aria-label="Open trades">
          <h2>Open trades</h2>
          {positions.length === 0 && <p className="small muted">None.</p>}
          {positions.map((p) => (
            <div key={p.id} className="watch-top">
              <span>
                {p.side.toUpperCase()} <Term k="lots">{p.lots}</Term> {p.symbol} <span className="muted small">{p.venue === "paper" ? "Paper" : "Real"}</span>
              </span>
              <Term k="pnl" className={`num ${Number(p.pnl) >= 0 ? "gain" : "loss"}`}>{money(p.pnl, p.currency, true)}</Term>
            </div>
          ))}
        </section>
        <PlanTab form={form} setForm={setForm} onSent={() => undefined} simulateOnly />
      </main>
    </div>
  );
}
