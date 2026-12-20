// The kill switch (T16/T29): one click from every screen opens the confirmation; one more stops everything.
// When it is on, the same button leads back: trading starts again only after the user confirms it (T26).
import { OctagonX } from "lucide-react";
import { useState } from "react";
import { api, ApiError } from "../api";
import { Dialog } from "./bits";

export function KillSwitch({ on, onDone, big = false, canResume = true }: { on: boolean; canResume?: boolean; onDone: (msg: string, error?: boolean) => void; big?: boolean }) {
  const [ask, setAsk] = useState(false);
  const kill = async () => {
    setAsk(false);
    try {
      const r = await api<{ venues?: Record<string, { to_do?: string[]; failed?: Record<string, string> }> }>("/v1/killswitch", { body: { close_positions: true } });
      const all = Object.values(r.venues ?? {});
      const own = all.reduce((n, v) => n + (v.to_do?.length ?? 0), 0);
      const failed = all.reduce((n, v) => n + Object.keys(v.failed ?? {}).length, 0);
      if (failed) onDone(`New trades are blocked, but ${failed} could not be closed: close them in your platform now`, true);
      else if (own) onDone(`New trades are blocked. Close ${own} yourself in your own platform now: see Trades`, true);
      else onDone("Kill switch on: all trades closed and new trades blocked");
    } catch (e) {
      onDone(e instanceof ApiError ? e.message : "Kill switch failed: close your trades in the platform itself", true);
    }
  };
  const resume = async () => {
    setAsk(false);
    try {
      await api("/v1/trading:resume", { body: { reviewed: true } });
      onDone("Trading is allowed again");
    } catch (e) {
      onDone(e instanceof ApiError ? e.message : "Could not switch trading on again", true);
    }
  };
  return (
    <>
      <button className={`btn btn-kill ${on ? "on" : ""} ${big ? "btn-kill-big" : ""}`} onClick={() => setAsk(true)} aria-label={on ? "Trading is stopped: review" : "Kill switch: close all trades"}>
        <OctagonX size={big ? 20 : 18} aria-hidden /> {on ? "Stopped" : "Stop all"}
      </button>
      {ask && !on && (
        <Dialog title="Stop all trading?" onClose={() => setAsk(false)}>
          <p>This closes every open trade at the market price, cancels pending orders and blocks new trades until you review.</p>
          <div className="actions">
            <button className="btn btn-danger" onClick={() => void kill()}>
              Yes, stop everything
            </button>
            <button className="btn btn-ghost" onClick={() => setAsk(false)} autoFocus>
              Cancel
            </button>
          </div>
        </Dialog>
      )}
      {ask && on && (
        <Dialog title="Trading is stopped" onClose={() => setAsk(false)}>
          <p>New trades are blocked. Look at your trades and the Journal first: what went wrong, and is it solved?</p>
          <div className="actions">
            {canResume ? (
              <button className="btn btn-primary" onClick={() => void resume()}>
                I reviewed it: allow new trades
              </button>
            ) : (
              <p className="note">To allow new trades again, use the app.</p>
            )}
            <button className="btn btn-danger" onClick={() => void kill()}>
              Close everything again
            </button>
            <button className="btn btn-ghost" onClick={() => setAsk(false)} autoFocus>
              Stay stopped
            </button>
          </div>
        </Dialog>
      )}
    </>
  );
}
