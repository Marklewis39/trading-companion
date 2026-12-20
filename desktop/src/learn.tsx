// T30 learn mode: glossary popovers (tap-to-explain), the "Explain like I'm new" switch and the skill level.
import { createContext, useContext, useEffect, useState, type ReactNode } from "react";
import { api } from "./api";
import type { LessonSummary } from "./types";

export interface GlossaryTerm {
  key: string;
  term: string;
  short: string;
  lesson: string | null;
}

export type Skill = "Beginner" | "Intermediate" | "Experienced";

interface LearnState {
  glossary: Record<string, GlossaryTerm>;
  lessons: LessonSummary[];
  skill: Skill | null;
  plain: boolean;
  setPlain: (on: boolean) => void;
  setSkill: (s: Skill) => void;
}

const Ctx = createContext<LearnState>({ glossary: {}, lessons: [], skill: null, plain: false, setPlain: () => {}, setSkill: () => {} });

const PLAIN_KEY = "tc.plain";

export function LearnProvider({ children, enabled = true }: { children: ReactNode; enabled?: boolean }) {
  const [glossary, setGlossary] = useState<Record<string, GlossaryTerm>>({});
  const [skill, setSkill] = useState<Skill | null>(null);
  const [lessons, setLessons] = useState<LessonSummary[]>([]);
  const [plainPref, setPlainPref] = useState<boolean | null>(() => {
    const v = localStorage.getItem(PLAIN_KEY);
    return v === null ? null : v === "1";
  });
  useEffect(() => {
    if (!enabled) return;
    api<Record<string, GlossaryTerm>>("/v1/learn/glossary").then(setGlossary, () => setGlossary({}));
    api<LessonSummary[]>("/v1/learn/lessons").then(setLessons, () => setLessons([]));
    api<{ skill: Skill | null }>("/v1/setup").then((s) => setSkill(s.skill ?? null), () => setSkill(null));
  }, [enabled]);
  const setPlain = (on: boolean) => {
    localStorage.setItem(PLAIN_KEY, on ? "1" : "0");
    setPlainPref(on);
  };
  // beginners get plain sentences unless they switched them off
  const plain = plainPref ?? skill === "Beginner";
  return <Ctx.Provider value={{ glossary, lessons, skill, plain, setPlain, setSkill }}>{children}</Ctx.Provider>;
}

export function useLearn(): LearnState {
  return useContext(Ctx);
}

/** A number or term the user can tap to get one plain sentence about it. */
export function Term({ k, children, className = "" }: { k: string; children: ReactNode; className?: string }) {
  const { glossary } = useLearn();
  const [open, setOpen] = useState(false);
  const [side, setSide] = useState<"left" | "right">("left");
  const g = glossary[k];
  const toggle = (e: { stopPropagation: () => void; preventDefault: () => void; currentTarget: Element }) => {
    e.stopPropagation();
    e.preventDefault();
    // open towards the side with more room so the box stays inside the narrow panel
    const r = e.currentTarget.getBoundingClientRect();
    setSide(r.left + r.width / 2 > (window.innerWidth || 0) / 2 ? "right" : "left");
    setOpen((o) => !o);
  };
  return (
    <span
      className={`term ${className}`}
      data-term={k}
      role="button"
      tabIndex={0}
      aria-expanded={open}
      aria-label={g ? `${g.term}: tap to explain` : undefined}
      onClick={toggle}
      onKeyDown={(e) => (e.key === "Enter" || e.key === " ") && toggle(e)}
    >
      {children}
      {open && (
        <span className={`popover popover-${side}`} role="tooltip">
          <strong>{g?.term ?? k.replace(/_/g, " ")}</strong> {g?.short ?? "Explanation loading…"}
          {g?.lesson && <span className="muted"> More in the Learn tab: {lessonName(g.lesson)}.</span>}
        </span>
      )}
    </span>
  );
}

// T30: which lesson explains a planner verdict reason (first match wins; order matters)
const REASON_LESSONS: [RegExp, string][] = [
  [/news|event|volatil/i, "news-and-volatility"],
  [/spread|cost|commission|swap/i, "orders-and-spreads"],
  [/smallest size|daily|loss limit|cooldown|in a row/i, "risk-per-trade"],
  [/stop|target|reward|\bR\b/i, "stops-and-targets"],
  [/lots?\b|risk|capital/i, "risk-per-trade"],
  [/odds|chance|coin flip|break.?even|average result|lose money/i, "reading-the-odds"],
  [/trend|choppy|range|direction/i, "trend-vs-range"],
  [/support|resistance|level/i, "support-resistance"],
];

export function lessonForReason(reason: string): string | null {
  return REASON_LESSONS.find(([re]) => re.test(reason))?.[1] ?? null;
}

/** A verdict reason, followed by the one-line takeaway of the lesson that explains it. */
export function ReasonWithLesson({ reason }: { reason: string }) {
  const { lessons } = useLearn();
  const id = lessonForReason(reason);
  const ls = lessons.find((x) => x.id === id);
  return (
    <>
      {reason}
      {ls && (
        <span className="muted small reason-lesson" data-lesson={ls.id}>
          {" "}
          Why it matters: {ls.takeaway} (Learn tab, lesson {ls.order}: {ls.title})
        </span>
      )}
    </>
  );
}

export function lessonName(id: string): string {
  const s = id.replace(/-/g, " ");
  return s.charAt(0).toUpperCase() + s.slice(1);
}

const NAMES: Record<string, string> = {
  XAUUSD: "gold", XAGUSD: "silver", EURUSD: "the euro", GBPUSD: "the pound", USDJPY: "the dollar (against the yen)",
  AUDUSD: "the Australian dollar", US30: "the Dow", US500: "the S&P 500", NAS100: "the Nasdaq", BTCUSD: "bitcoin",
  ETHUSD: "ether", BTCUSDT: "bitcoin", ETHUSDT: "ether",
};

/** "gold" for XAUUSD.m, otherwise the symbol itself. */
export function marketName(symbol: string): string {
  const base = symbol.replace(/\.[a-z]+$/i, "").replace("/", "").toUpperCase();
  return NAMES[base] ?? symbol;
}

/** A tiny, safe Markdown renderer for lessons: headings, paragraphs, bullet and numbered lists, tables, bold. */
export function Markdown({ text }: { text: string }) {
  const blocks = text.split(/\n\s*\n/);
  return (
    <div className="lesson-body">
      {blocks.map((b, i) => {
        const lines = b.split("\n").filter((l) => l.trim());
        if (lines.length === 0) return null;
        if (lines[0].startsWith("## ")) {
          const rest = lines.slice(1).join(" ");
          return (
            <div key={i}>
              <h3>{inline(lines[0].slice(3))}</h3>
              {rest && <p>{inline(rest)}</p>}
            </div>
          );
        }
        if (lines.every((l) => l.trim().startsWith("|"))) {
          const rows = lines.filter((l) => !/^\|\s*-/.test(l.trim())).map((l) => l.trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim()));
          return (
            <table key={i} className="lesson-table">
              <thead><tr>{rows[0].map((c) => <th key={c}>{inline(c)}</th>)}</tr></thead>
              <tbody>{rows.slice(1).map((r, j) => <tr key={j}>{r.map((c, k) => <td key={k}>{inline(c)}</td>)}</tr>)}</tbody>
            </table>
          );
        }
        if (lines.every((l) => /^\s*- /.test(l) || /^\s{2,}\S/.test(l))) {
          return <ul key={i}>{joinItems(lines, /^\s*- /).map((l, j) => <li key={j}>{inline(l)}</li>)}</ul>;
        }
        if (lines.every((l) => /^\s*\d+\. /.test(l) || /^\s{2,}\S/.test(l))) {
          return <ol key={i}>{joinItems(lines, /^\s*\d+\. /).map((l, j) => <li key={j}>{inline(l)}</li>)}</ol>;
        }
        return <p key={i}>{inline(lines.join(" "))}</p>;
      })}
    </div>
  );
}

function joinItems(lines: string[], marker: RegExp): string[] {
  const out: string[] = [];
  for (const l of lines) {
    if (marker.test(l)) out.push(l.replace(marker, ""));
    else if (out.length) out[out.length - 1] += " " + l.trim();
  }
  return out;
}

function inline(s: string): ReactNode[] {
  return s.split(/(\*\*[^*]+\*\*)/g).map((part, i) => (part.startsWith("**") ? <strong key={i}>{part.slice(2, -2)}</strong> : part));
}
