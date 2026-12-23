// T25: the built-in system check, backup and restore. The check says whether the app works, never whether a
// strategy makes money.
import { useEffect, useRef, useState } from "react";
import { api, ApiError } from "../api";
import { inShell, restartCore } from "../shell";
import type { SystemInfo } from "../types";
import { Dialog, ErrorNote } from "./bits";

const MARK = { pass: "OK", warn: "Note", fail: "Failed" } as const;
const MAX_MB = 20;

async function base64(file: File): Promise<string> {
  const bytes = new Uint8Array(await file.arrayBuffer());
  let s = "";
  for (let i = 0; i < bytes.length; i += 0x8000) s += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return btoa(s);
}

export function SystemCard() {
  const [info, setInfo] = useState<SystemInfo | null>(null);
  const [busy, setBusy] = useState<"check" | "backup" | "restore" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [file, setFile] = useState<File | null>(null);
  const picker = useRef<HTMLInputElement>(null);

  const [update, setUpdate] = useState<{ text: string; url?: string } | null>(null);

  const load = () => api<SystemInfo>("/v1/system").then(setInfo, () => setInfo(null));
  useEffect(() => void load(), []);

  const run = async (what: "check" | "backup" | "restore", job: () => Promise<void>) => {
    setBusy(what);
    setError(null);
    setNote(null);
    try {
      await job();
      await load();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "The core is not reachable");
    } finally {
      setBusy(null);
    }
  };

  const backup = () => run("backup", async () => setNote(`Saved to ${(await api<{ file: string }>("/v1/system/backup", { body: {} })).file}`));

  const restore = (f: File) =>
    run("restore", async () => {
      setFile(null);
      if (f.size > MAX_MB * 1024 * 1024) return setError(`That file is larger than ${MAX_MB} MB, so it cannot be restored here.`);
      await api("/v1/system/restore", { body: { content: await base64(f) } });
      setNote("The backup is complete. It is put back when the app restarts.");
      if (inShell) await restartCore();
    });

  if (!info) return null;
  const check = info.check;
  return (
    <section className="card stack-s" aria-label="System">
      <h2>System</h2>
      <p className="small muted">Version {info.version}</p>
      <button className="btn" onClick={() => void api<{ text: string; url?: string }>("/v1/system/update").then(setUpdate, () => setUpdate({ text: "The core is not reachable" }))}>
        Check for updates
      </button>
      {update && (
        <div className="note" role="status" aria-label="Updates">
          {update.text}
          {update.url && <> Download the setup file from {update.url} and run it. Your journal and settings stay.</>}
        </div>
      )}
      {info.orders_held.map((t) => (
        <div key={t} className="note note-warn">
          {t}. Orders to a connected account are held back; practice trades still work.
        </div>
      ))}
      <button className="btn" disabled={busy !== null} onClick={() => void run("check", async () => void (await api("/v1/system/check", { body: {} })))}>
        {busy === "check" ? "Checking (up to a minute)…" : "Run system check"}
      </button>
      {check && (
        <div className="stack-s" role="status">
          <strong>{check.ok ? "Everything works." : "Something does not work."}</strong>
          <ul className="small syslist">
            {check.stages.map((s) => (
              <li key={s.id}>
                <strong>{MARK[s.status]}</strong> {s.name}: {s.detail}
              </li>
            ))}
          </ul>
          <p className="small muted">{check.note}</p>
        </div>
      )}
      <button className="btn" disabled={busy !== null} onClick={() => void backup()}>
        {busy === "backup" ? "Saving…" : "Save a backup"}
      </button>
      <button className="btn" disabled={busy !== null} onClick={() => picker.current?.click()}>
        Restore a backup
      </button>
      <input
        ref={picker}
        type="file"
        accept=".zip"
        hidden
        aria-label="Backup file"
        onChange={(e) => {
          setFile(e.target.files?.[0] ?? null);
          e.target.value = "";
        }}
      />
      <p className="small muted">A backup holds your journal, practice account and settings. It never holds API keys or passwords.</p>
      {info.restore_waiting && <div className="note">A backup is waiting. It is put back when the app restarts.</div>}
      {note && <div className="note">{note}</div>}
      <ErrorNote text={error} />
      {info.crash_folder && (
        <p className="small muted">The app stopped unexpectedly before. The reports are in {info.crash_folder}. They stay on this PC unless you send them to someone.</p>
      )}
      {file && (
        <Dialog title="Restore this backup?" onClose={() => setFile(null)}>
          <p>Your journal, practice account and settings here are replaced by the ones in {file.name}. What you have now is saved first.</p>
          <p>The bot starts in Paper mode afterwards. Limits that allow more risk than yours start after 24 hours.</p>
          <div className="actions">
            <button className="btn btn-primary" onClick={() => void restore(file)}>
              Restore
            </button>
            <button className="btn btn-ghost" onClick={() => setFile(null)}>
              Cancel
            </button>
          </div>
        </Dialog>
      )}
    </section>
  );
}
