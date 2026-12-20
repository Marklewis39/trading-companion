// Formatting helpers: every number shown with its unit.

export function money(v: string | number | null | undefined, ccy = "USD", signed = false): string {
  if (v === null || v === undefined || v === "") return "—";
  const n = typeof v === "number" ? v : Number(v);
  if (!Number.isFinite(n)) return "—";
  const s = Math.abs(n).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const sign = n < 0 ? "−" : signed && n > 0 ? "+" : "";
  const sym = ccy === "USD" || ccy === "USDT" ? "$" : "";
  return sym ? `${sign}${sym}${s}` : `${sign}${s} ${ccy}`;
}

export function pct(v: number | null | undefined, digits = 0): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return "—";
  return `${(v * 100).toFixed(digits)}%`;
}

/** Hours/minutes/days → ISO 8601 duration for the API ("PT8H", "P2D"). */
export function isoDuration(amount: number, unit: "minutes" | "hours" | "days"): string {
  if (unit === "days") return `P${amount}D`;
  return unit === "hours" ? `PT${amount}H` : `PT${amount}M`;
}

/** "in 2 h 05 min" / "in 3 days" / "now". */
export function until(iso: string, now: Date = new Date()): string {
  const ms = new Date(iso).getTime() - now.getTime();
  if (ms <= 0) return "now";
  const min = Math.floor(ms / 60000);
  if (min < 60) return `in ${min} min`;
  const h = Math.floor(min / 60);
  if (h < 48) return `in ${h} h ${String(min % 60).padStart(2, "0")} min`;
  return `in ${Math.floor(h / 24)} days`;
}

/** How long ago, for headlines: "5 min ago", "3 h ago", "2 days ago". */
export function ago(iso: string, now: Date = new Date()): string {
  const min = Math.max(0, Math.floor((now.getTime() - new Date(iso).getTime()) / 60000));
  if (min < 1) return "just now";
  if (min < 60) return `${min} min ago`;
  const h = Math.floor(min / 60);
  return h < 48 ? `${h} h ago` : `${Math.floor(h / 24)} days ago`;
}

export function price(v: string | null | undefined): string {
  return v === null || v === undefined ? "—" : v;
}

export const MODE_LABEL: Record<string, string> = {
  paper: "Paper",
  suggest: "Suggest",
  approve: "Approve",
  auto: "Auto",
};

/** Parse the API's ISO durations ("PT8H", "P1DT12H", "PT30M") into form values. */
export function parseDuration(iso: string): { amount: number; unit: "minutes" | "hours" | "days" } | null {
  const m = iso.match(/^P(?:(\d+(?:\.\d+)?)D)?(?:T(?:(\d+(?:\.\d+)?)H)?(?:(\d+(?:\.\d+)?)M)?(?:(\d+(?:\.\d+)?)S)?)?$/);
  if (!m) return null;
  const minutes = Number(m[1] ?? 0) * 1440 + Number(m[2] ?? 0) * 60 + Number(m[3] ?? 0) + Number(m[4] ?? 0) / 60;
  if (minutes <= 0) return null;
  if (minutes % 1440 === 0) return { amount: minutes / 1440, unit: "days" };
  if (minutes % 60 === 0) return { amount: minutes / 60, unit: "hours" };
  return { amount: Math.round(minutes), unit: "minutes" };
}

/** "in 2 h 05 min" for the future, "35 min ago" / "3 h ago" for the past (news that has been released). */
export function when(iso: string, now: Date = new Date()): string {
  const ms = new Date(iso).getTime() - now.getTime();
  if (ms > 0) return until(iso, now);
  const min = Math.floor(-ms / 60000);
  if (min < 1) return "just now";
  if (min < 60) return `${min} min ago`;
  return `${Math.floor(min / 60)} h ago`;
}
