// T23/T26: messages to the user's phone. The channel link holds a secret: it goes to the core's vault and is never
// shown again. A code that the user types back proves that messages arrive.
import { useEffect, useState } from "react";
import { api, ApiError } from "../api";
import type { AlertsView } from "../types";
import { ErrorNote } from "./bits";

const say = (e: unknown) => (e instanceof ApiError ? e.message : "The core is not reachable");
const WAYS = {
  ntfy: { label: "ntfy (easiest, no account)", help: "Install the free ntfy app. Press + and subscribe to a topic name that nobody can guess: whoever knows the name can read your alerts. Type the same name here.", field: "Topic name", hint: "a long name only you know" },
  telegram: { label: "Telegram", help: "In Telegram, write to @BotFather and make a bot; it gives you a token. Send your bot any message, then ask @userinfobot for your chat number.", field: "Bot token", hint: "" },
  other: { label: "Something else", help: "Any link the Apprise library understands, for example for email, Pushover or Discord.", field: "Apprise link", hint: "service://…" },
} as const;
type Way = keyof typeof WAYS;

export function linkFor(way: Way, secret: string, chat: string): string {
  const s = secret.trim();
  if (way === "ntfy") return `ntfy://${encodeURIComponent(s)}`;
  if (way === "telegram") return `tgram://${s}/${chat.trim()}`;
  return s;
}

export function AlertsCard() {
  const [view, setView] = useState<AlertsView | null>(null);
  const [way, setWay] = useState<Way>("ntfy");
  const [secret, setSecret] = useState("");
  const [chat, setChat] = useState("");
  const [code, setCode] = useState("");
  const [sent, setSent] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [quiet, setQuiet] = useState({ start: "", end: "" });

  const show = (v: AlertsView) => (setView(v), setQuiet({ start: v.quiet_start ?? "", end: v.quiet_end ?? "" }));
  const load = () => api<AlertsView>("/v1/alerts").then(show);
  useEffect(() => void load().catch(() => setView(null)), []);

  const run = async (job: () => Promise<unknown>) => {
    setError(null);
    try {
      await job();
    } catch (e) {
      setError(say(e));
    }
  };
  const add = () =>
    run(async () => {
      await api("/v1/credentials", { body: { kind: "notify_url", label: WAYS[way].label, value: linkFor(way, secret, chat) } });
      setSecret("");
      setChat("");
      await load();
      await api("/v1/alerts/test", { body: {} });
      setSent(true);
    });
  const again = () => run(async () => (await api("/v1/alerts/test", { body: {} }), setSent(true)));
  const confirm = () => run(async () => (show(await api<AlertsView>("/v1/alerts/confirm", { body: { code } })), setSent(false), setCode("")));
  const remove = (id: string) => run(async () => (await api(`/v1/credentials/${id}`, { method: "DELETE" }), await load()));
  const saveQuiet = () =>
    run(async () => show(await api<AlertsView>("/v1/alerts", { method: "PUT", body: { quiet_start: quiet.start || null, quiet_end: quiet.end || null, tz: Intl.DateTimeFormat().resolvedOptions().timeZone } })));

  if (!view) return null;
  const w = WAYS[way];
  const full = secret.trim() && (way !== "telegram" || chat.trim());
  return (
    <section className="card stack-s" aria-label="Phone alerts">
      <h2>Phone alerts</h2>
      <p className="small muted">A message when a trade opens or closes, waits for your OK, or something needs you. Messages never hold account numbers or balances.</p>
      {view.channels.map((c) => (
        <div key={c.id} className="row">
          <span>{c.label}</span>
          <button className="btn btn-ghost" onClick={() => void remove(c.id)} aria-label={`Remove ${c.label}`}>
            Remove
          </button>
        </div>
      ))}
      {view.channels.length > 0 && view.confirmed && <p className="note" role="status">Messages reach your phone.</p>}
      {view.channels.length > 0 && !view.confirmed && (
        <div className="stack-s">
          {sent && <p className="note" role="status">We sent a code to your phone. Type it here.</p>}
          <label>
            Code from the message
            <input inputMode="numeric" value={code} onChange={(e) => setCode(e.target.value)} autoComplete="one-time-code" />
          </label>
          <div className="actions">
            <button className="btn btn-primary" disabled={code.trim().length < 6} onClick={() => void confirm()}>
              Confirm
            </button>
            <button className="btn" onClick={() => void again()}>
              Send a code
            </button>
          </div>
        </div>
      )}
      <details>
        <summary>Add a channel</summary>
        <div className="stack-s">
          <label>
            How
            <select value={way} onChange={(e) => setWay(e.target.value as Way)}>
              {Object.entries(WAYS).map(([k, v]) => (
                <option key={k} value={k}>{v.label}</option>
              ))}
            </select>
          </label>
          <p className="small muted">{w.help}</p>
          <label>
            {w.field}
            <input type="password" autoComplete="off" value={secret} placeholder={w.hint} onChange={(e) => setSecret(e.target.value)} />
          </label>
          {way === "telegram" && (
            <label>
              Chat number
              <input value={chat} onChange={(e) => setChat(e.target.value)} />
            </label>
          )}
          <button className="btn" disabled={!full} onClick={() => void add()}>
            Add and send a code
          </button>
        </div>
      </details>
      {view.channels.length > 0 && (
        <details>
          <summary>Quiet hours</summary>
          <div className="stack-s">
            <p className="small muted">Small things wait until the morning. Warnings and questions always come through.</p>
            <label>
              From
              <input type="time" value={quiet.start} onChange={(e) => setQuiet({ ...quiet, start: e.target.value })} />
            </label>
            <label>
              Until
              <input type="time" value={quiet.end} onChange={(e) => setQuiet({ ...quiet, end: e.target.value })} />
            </label>
            <button className="btn" onClick={() => void saveQuiet()}>
              Save quiet hours
            </button>
          </div>
        </details>
      )}
      <ErrorNote text={error} />
    </section>
  );
}
