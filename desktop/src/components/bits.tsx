import { AlertTriangle, Ban, CheckCircle2, CircleAlert, X } from "lucide-react";
import { useEffect, useRef, type ReactNode } from "react";
import type { Verdict } from "../types";
import { pct } from "../format";
import { Term } from "../learn";

const VERDICT: Record<Verdict, { label: string; icon: typeof CheckCircle2; hint: string }> = {
  go: { label: "Go", icon: CheckCircle2, hint: "Odds and costs look reasonable" },
  caution: { label: "Caution", icon: AlertTriangle, hint: "Possible, but read the reasons" },
  warn: { label: "Warn", icon: CircleAlert, hint: "The odds are against this plan" },
  blocked: { label: "Blocked", icon: Ban, hint: "Breaks one of your risk rules" },
};

/** Colour + icon + word: never colour alone. */
export function VerdictBadge({ verdict }: { verdict: Verdict }) {
  const v = VERDICT[verdict];
  const Icon = v.icon;
  return (
    <span className={`verdict verdict-${verdict}`} title={v.hint} role="status">
      <Icon size={18} aria-hidden /> {v.label}
    </span>
  );
}

export function OddsBar({ label, value, kind, range, term = "odds" }: { label: string; value: number; kind: "good" | "bad" | "neutral"; range?: [number, number]; term?: string }) {
  return (
    <div className="odds">
      <div className="odds-head">
        <span>{label}</span>
        <Term k={term}>
          <strong className="num">{pct(value)}</strong>
        </Term>
      </div>
      <div className={`odds-track odds-${kind}`} role="meter" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(value * 100)} aria-label={label}>
        <div className="odds-fill" style={{ width: `${Math.max(0, Math.min(1, value)) * 100}%` }} />
      </div>
      {range && pct(range[0]) !== pct(range[1]) && (
        <div className="muted small">
          <Term k="odds_range">
            likely between {pct(range[0])} and {pct(range[1])}
          </Term>
        </div>
      )}
    </div>
  );
}

export function Help({ text }: { text: string }) {
  return (
    <span className="help" title={text} aria-label={text} tabIndex={0}>
      ?
    </span>
  );
}

export function Row({ label, help, term, children }: { label: string; help?: string; term?: string; children: ReactNode }) {
  return (
    <div className="kv">
      <span className="muted">
        {label} {help && <Help text={help} />}
      </span>
      {term ? (
        <Term k={term} className="num">
          {children}
        </Term>
      ) : (
        <span className="num">{children}</span>
      )}
    </div>
  );
}

export function Dialog({ title, children, onClose }: { title: string; children: ReactNode; onClose: () => void }) {
  const ref = useRef<HTMLDivElement>(null);
  // Once, when it opens: onClose is new on every render, so focusing below would take the keyboard from a text box at each letter.
  useEffect(() => {
    if (!ref.current?.contains(document.activeElement)) ref.current?.focus();
  }, []);
  useEffect(() => {
    const esc = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", esc);
    return () => window.removeEventListener("keydown", esc);
  }, [onClose]);
  return (
    <div className="backdrop" onClick={onClose}>
      <div className="dialog" role="dialog" aria-modal aria-label={title} tabIndex={-1} ref={ref} onClick={(e) => e.stopPropagation()}>
        <div className="dialog-head">
          <h2>{title}</h2>
          <button className="icon-btn" onClick={onClose} aria-label="Close">
            <X size={18} />
          </button>
        </div>
        {children}
      </div>
    </div>
  );
}

export function ErrorNote({ text }: { text: string | null }) {
  if (!text) return null;
  return (
    <div className="note note-bad" role="alert">
      <CircleAlert size={16} aria-hidden /> {text}
    </div>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <div className="empty">{children}</div>;
}
