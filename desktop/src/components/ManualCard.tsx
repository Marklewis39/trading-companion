// Manual mode (T06): the app works out the trade, the user places it in their own platform and tells the app here.
import { Check, ClipboardCopy, QrCode, X } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { renderSVG } from "uqr";
import { api, ApiError } from "../api";
import { money } from "../format";
import { Term } from "../learn";
import type { ManualPosition, ManualTicket, ManualView } from "../types";
import { Dialog, ErrorNote, Help, Row } from "./bits";

const TITLE: Record<ManualTicket["kind"], string> = { open: "Place this trade", change: "Change the stop or target", close: "Close this trade now" };

export function ManualCard({ refresh }: { refresh: () => void }) {
  const [m, setM] = useState<ManualView | null>(null);
  const [error, setError] = useState<string | null>(null);
  const load = useCallback(() => api<ManualView>("/v1/manual").then(setM, () => undefined), []);
  useEffect(() => {
    void load();
    const t = setInterval(() => void load(), 3000);
    return () => clearInterval(t);
  }, [load]);
  if (!m?.on) return null;

  const act = async (path: string, body: unknown = {}, method = "POST") => {
    setError(null);
    try {
      setM({ on: true, ...(await api<Omit<ManualView, "on">>(path, { method, body })) });
      refresh();
      return true;
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "The core is not reachable");
      return false;
    }
  };
  return (
    <>
      <ErrorNote text={error} />
      {m.tickets.map((t) => (
        <TicketCard key={t.id} t={t} currency={m.account.currency} act={act} />
      ))}
      {m.positions.filter((p) => p.touched).map((p) => (
        <TouchedCard key={p.id} p={p} act={act} />
      ))}
      <AccountCard m={m} act={act} />
    </>
  );
}

type Act = (path: string, body?: unknown, method?: string) => Promise<boolean>;

function TicketCard({ t, currency, act }: { t: ManualTicket; currency: string; act: Act }) {
  const [price, setPrice] = useState(t.price ?? "");
  const [profit, setProfit] = useState("");
  const [qr, setQr] = useState(false);
  const [copied, setCopied] = useState(false);
  const needPrice = t.kind !== "change";
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(t.text);
      setCopied(true);
    } catch {
      setQr(true); // no clipboard: the same text is under the code
    }
  };
  return (
    <section className="card stack-s approval" aria-label={TITLE[t.kind]}>
      <strong>{TITLE[t.kind]}</strong>
      <pre className="ticket" aria-label="Trade ticket">
        <Term k="ticket">{t.text}</Term>
      </pre>
      <div className="actions">
        <button className="btn btn-ghost" onClick={() => void copy()}>
          <ClipboardCopy size={16} aria-hidden /> {copied ? "Copied" : "Copy"}
        </button>
        <button className="btn btn-ghost" onClick={() => setQr(true)}>
          <QrCode size={16} aria-hidden /> Show QR code
        </button>
      </div>
      {needPrice && (
        <label>
          {t.kind === "open" ? "Price you got" : "Price it closed at"} <Help text="Read it in your own platform. It is often a little different from the price on the ticket." />
          <input inputMode="decimal" value={price} onChange={(e) => setPrice(e.target.value)} />
        </label>
      )}
      {t.kind === "close" && (
        <label>
          Result your platform shows ({currency}, optional) <Help text="With fees and swaps included. Left empty, the app works it out from the prices." />
          <input inputMode="text" value={profit} onChange={(e) => setProfit(e.target.value)} />
        </label>
      )}
      <div className="actions">
        <button
          className="btn btn-primary"
          disabled={needPrice && !(Number(price) > 0)}
          onClick={() => void act(`/v1/manual/tickets/${t.id}:done`, { ...(needPrice ? { price } : {}), ...(profit.trim() && Number.isFinite(Number(profit)) ? { profit: profit.trim() } : {}) })}
        >
          <Check size={18} aria-hidden /> {t.kind === "open" ? "I placed it" : "I did it"}
        </button>
        <button className="btn btn-ghost" onClick={() => void act(`/v1/manual/tickets/${t.id}:skip`)}>
          <X size={18} aria-hidden /> {t.kind === "open" ? "I skipped it" : "Not now"}
        </button>
      </div>
      {qr && (
        <Dialog title="Scan with your phone" onClose={() => setQr(false)}>
          {/* our own text, drawn as squares: no part of it can become markup */}
          <div className="qr" role="img" aria-label="QR code with the ticket" dangerouslySetInnerHTML={{ __html: renderSVG(t.text, { border: 2 }) }} />
          <p className="small muted">Your phone's camera shows the ticket as text. It opens nothing and sends nothing.</p>
          <button className="btn" onClick={() => setQr(false)} autoFocus>
            Done
          </button>
        </Dialog>
      )}
    </section>
  );
}

function TouchedCard({ p, act }: { p: ManualPosition; act: Act }) {
  const level = p.touched === "stop" ? p.stop_loss : p.take_profit;
  const [price, setPrice] = useState(level ?? "");
  return (
    <section className="card stack-s approval" aria-label="Did this trade close?">
      <strong>
        Did your {p.side} {p.symbol} trade close?
      </strong>
      <p className="small">
        The price reached your {p.touched === "stop" ? "stop-loss" : "target"} at <Term k={p.touched === "stop" ? "stop_loss" : "take_profit"}>{level}</Term>.
      </p>
      <label>
        Price it closed at
        <input inputMode="decimal" value={price} onChange={(e) => setPrice(e.target.value)} />
      </label>
      <div className="actions">
        <button className="btn btn-primary" disabled={!(Number(price) > 0)} onClick={() => void act(`/v1/manual/positions/${p.id}:closed`, { price })}>
          Yes, it closed
        </button>
        <button className="btn btn-ghost" onClick={() => void act(`/v1/manual/positions/${p.id}:still_open`)}>
          No, still open
        </button>
      </div>
    </section>
  );
}

function AccountCard({ m, act }: { m: ManualView; act: Act }) {
  const [edit, setEdit] = useState(false);
  const [balance, setBalance] = useState(m.account.balance);
  const [currency, setCurrency] = useState(m.account.currency);
  const [symbol, setSymbol] = useState("XAUUSD");
  const [c, setC] = useState<{ contract_size: string; lot_min: string; lot_step: string } | null>(null);
  const lookUp = async () => {
    try {
      setC(await api(`/v1/manual/contracts/${encodeURIComponent(symbol.trim())}`));
    } catch {
      setC(null);
    }
  };
  return (
    <section className="card stack-s" aria-label="Your account (manual mode)">
      <strong>Your account (manual mode)</strong>
      <Row label="Balance" term="balance">{money(m.account.balance, m.account.currency)}</Row>
      <Row label="With open trades" term="equity">{money(m.account.equity, m.account.currency)}</Row>
      {!edit ? (
        <button className="btn btn-ghost" onClick={() => (setEdit(true), setBalance(m.account.balance), setCurrency(m.account.currency))}>
          Change balance or contract sizes
        </button>
      ) : (
        <>
          <label>
            Balance in your own account <Help text="Copy it from your platform. The app sizes trades with it." />
            <input inputMode="decimal" value={balance} onChange={(e) => setBalance(e.target.value)} />
          </label>
          <label>
            Currency
            <input value={currency} maxLength={5} disabled={!m.account.can_change_currency} onChange={(e) => setCurrency(e.target.value.toUpperCase())} />
          </label>
          <button className="btn btn-primary" disabled={!(Number(balance) > 0) || currency.length < 3} onClick={() => void act("/v1/manual/account", { balance, currency }, "PUT").then((ok) => ok && setEdit(false))}>
            Save balance
          </button>
          <label>
            Market <Help text="Brokers differ: one lot of gold is 100 ounces at most of them, 10 or 1 at some. Look in your platform under the market's details." />
            <input value={symbol} onChange={(e) => (setSymbol(e.target.value), setC(null))} />
          </label>
          <button className="btn btn-ghost" onClick={() => void lookUp()}>
            Show its contract
          </button>
          {c && (
            <>
              {(
                [
                  ["contract_size", "Units in one lot"],
                  ["lot_min", "Smallest size (lots)"],
                  ["lot_step", "Size step (lots)"],
                ] as const
              ).map(([k, label]) => (
                <label key={k}>
                  {label}
                  <input inputMode="decimal" value={c[k]} onChange={(e) => setC({ ...c, [k]: e.target.value })} />
                </label>
              ))}
              <button className="btn btn-primary" disabled={![c.contract_size, c.lot_min, c.lot_step].every((v) => Number(v) > 0)}
                onClick={() => void act(`/v1/manual/contracts/${encodeURIComponent(symbol.trim())}`, { contract_size: c.contract_size, lot_min: c.lot_min, lot_step: c.lot_step }, "PUT").then((ok) => ok && setC(null))}>
                Save contract
              </button>
            </>
          )}
          <button className="btn btn-ghost" onClick={() => setEdit(false)}>
            Done
          </button>
        </>
      )}
    </section>
  );
}
