// T26: what must be true before the bot may trade real money by itself. The core looks for the evidence of each item;
// this card shows it and starts the two tests.
import { Check, Circle } from "lucide-react";
import { useEffect, useState } from "react";
import { api, ApiError } from "../api";
import type { GoLiveView } from "../types";
import { Dialog, ErrorNote } from "./bits";

const say = (e: unknown) => (e instanceof ApiError ? e.message : "The core is not reachable");

export function GoLiveCard() {
  const [view, setView] = useState<GoLiveView | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [ask, setAsk] = useState(false);
  const [symbol, setSymbol] = useState("EURUSD");
  const [steps, setSteps] = useState<string[] | null>(null);

  useEffect(() => void api<GoLiveView>("/v1/golive").then(setView, () => setView(null)), []);

  const review = async () => {
    setError(null);
    try {
      setView(await api<GoLiveView>("/v1/golive/limits", { body: {} }));
    } catch (e) {
      setError(say(e));
    }
  };

  const test = async () => {
    setAsk(false);
    setError(null);
    setSteps(null);
    setBusy(true);
    try {
      const r = await api<GoLiveView & { steps: string[] }>("/v1/golive/test-broker", { body: { symbol: symbol.trim() } });
      setSteps(r.steps);
      setView(r);
    } catch (e) {
      setError(say(e));
    } finally {
      setBusy(false);
    }
  };

  if (!view) return null;
  const open = view.items.filter((i) => !i.done).length;
  return (
    <section className="card stack-s" aria-label="Before real money">
      <h2>Before real money</h2>
      <p className="small muted">The bot may not trade real money by itself until every line below is done. There is no way around it.</p>
      <ul className="checklist">
        {view.items.map((i) => (
          <li key={i.id} className={i.done ? "is-done" : ""}>
            {i.done ? <Check size={18} aria-label="Done" /> : <Circle size={18} aria-label="Open" />}
            <span>
              <strong>{i.name}</strong>
              <span className="small muted">{i.detail}</span>
              {i.id === "limits" && !i.done && (
                <button className="btn" onClick={() => void review()}>
                  I read these limits and they are right for me
                </button>
              )}
              {i.id === "demo_test" && !i.done && view.demo && (
                <button className="btn" disabled={busy} onClick={() => setAsk(true)}>
                  {busy ? "Testing…" : "Test this broker"}
                </button>
              )}
            </span>
          </li>
        ))}
      </ul>
      <p className="note" role="status">
        {open === 0 ? "Everything is done. Start small." : open === 1 ? "One line is still open." : `${open} lines are still open.`}
      </p>
      {steps && <p className="small muted">The test passed: {steps.join("; ")}.</p>}
      <ErrorNote text={error} />
      <h3>After that</h3>
      <ul className="small syslist">
        {view.afterwards.map((t) => (
          <li key={t}>{t}</li>
        ))}
      </ul>
      {view.shadow && (
        <>
          <h3>Practice against the real broker</h3>
          <p className="small">{view.shadow.text}</p>
          {view.shadow.reasons.map((r) => (
            <p key={r} className="small muted">{r}</p>
          ))}
        </>
      )}
      {ask && (
        <Dialog title="Test this demo account?" onClose={() => setAsk(false)}>
          <p>The bot opens one trade of the smallest size on your demo account, moves its stop, closes it, and places one waiting order that it takes back. It takes a few seconds. No real money is involved.</p>
          <label>
            Market
            <input value={symbol} onChange={(e) => setSymbol(e.target.value)} />
          </label>
          <div className="actions">
            <button className="btn btn-primary" disabled={!symbol.trim()} onClick={() => void test()}>
              Run the test
            </button>
            <button className="btn btn-ghost" onClick={() => setAsk(false)}>
              Cancel
            </button>
          </div>
        </Dialog>
      )}
    </section>
  );
}
