// T24: connect the browser extension with a code, or disconnect it.
import { useEffect, useState } from "react";
import { api, ApiError } from "../api";
import { ErrorNote } from "./bits";

interface Pairing {
  extension_id: string;
  paired: string[];
}

export function ExtensionCard() {
  const [view, setView] = useState<Pairing | null>(null);
  const [code, setCode] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const load = () => api<Pairing>("/v1/pairing").then(setView, () => setView(null));
  useEffect(() => void load(), []);

  // while the code is shown, look whether the browser used it
  useEffect(() => {
    if (!code) return;
    const every = setInterval(() => {
      void api<Pairing>("/v1/pairing").then((v) => v.paired.length > 0 && (setView(v), setCode(null)), () => undefined);
    }, 1500);
    const end = setTimeout(() => setCode(null), 120_000);
    return () => (clearInterval(every), clearTimeout(end));
  }, [code]);

  const run = async (job: () => Promise<unknown>) => {
    setError(null);
    try {
      await job();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "The core is not reachable");
    }
  };
  if (!view) return null;
  const start = () => run(async () => setCode((await api<{ code: string }>("/v1/pairing/start", { body: { extension_id: view.extension_id } })).code));
  const remove = (id: string) => run(async () => (await api(`/v1/pairing/${id}`, { method: "DELETE" }), await load()));
  return (
    <section className="card stack-s" aria-label="Browser extension">
      <h2>Browser extension</h2>
      <p className="small muted">
        Shows the bot's analysis beside your chart in Chrome or Edge. It can read, simulate, approve a trade the bot proposed, and stop everything. It cannot change settings or start a trade.
      </p>
      {view.paired.map((id) => (
        <div key={id} className="row">
          <span>Connected</span>
          <button className="btn btn-ghost" onClick={() => void remove(id)}>
            Disconnect
          </button>
        </div>
      ))}
      {code && (
        <p className="note" role="status">
          Type this code in the extension within two minutes: <strong className="paircode">{code}</strong>
        </p>
      )}
      {!code && view.paired.length === 0 && (
        <button className="btn" onClick={() => void start()}>
          Connect the browser
        </button>
      )}
      <ErrorNote text={error} />
    </section>
  );
}
