export type Verdict = "go" | "caution" | "warn" | "blocked";

export interface Summary {
  connected: boolean;
  venue: "live" | "paper";
  mode: string;
  open_pnl: string;
  open_positions: number;
  currency: string;
  next_event: { title: string; currency: string; time_utc: string } | null;
  alerts: number;
  kill_switch: boolean;
  awaiting_approval: number;
  source?: Source;
  setup_done?: boolean;
}

export interface Source {
  kind: "mt5" | "demo";
  label: string;
  demo?: boolean;
  real?: boolean;
  account?: string;
  error?: string;
}

/** T06: a platform the user can choose, as the core describes it. */
export interface PlatformInfo {
  id: string;
  name: string;
  about: string;
  steps: string[];
  choices: { key: string; label: string; only_if: { key: string; values: string[] } | null; options: { value: string; label: string }[] }[];
  secrets: { kind: string; label: string; only_if: { key: string; values: string[] } | null; optional: boolean; saved: string | null }[];
}

/** T06: manual mode. Only ``on`` is there when it is switched off. */
export interface ManualTicket {
  id: string;
  kind: "open" | "change" | "close";
  symbol: string;
  price: string | null;
  text: string;
}
export interface ManualPosition {
  id: string;
  symbol: string;
  side: string;
  stop_loss: string | null;
  take_profit: string | null;
  touched: "stop" | "target" | null;
}
export interface ManualView {
  on: boolean;
  account: { balance: string; equity: string; currency: string; leverage: string; can_change_currency: boolean };
  tickets: ManualTicket[];
  positions: ManualPosition[];
}

export interface TradingPlan {
  name: string;
  side: "buy" | "sell";
  entry: { if: string; [k: string]: unknown }[];
  exit: { mode: string; r?: number };
  stop: { mode: string; mult?: number };
  management: string;
  risk: { risk_pct?: number; max_trades_per_day: number };
}

export interface SetupInfo {
  onboarding: {
    done: boolean;
    risk_statement_accepted: boolean;
    experience: "new" | "some" | "experienced" | null;
    check_frequency: "daily" | "few" | "often" | null;
    markets: string[];
    risk_capital_ok: boolean | null;
    platform: string; // "mt5", "demo" or an id from ``platforms``
    platform_settings?: Record<string, string>;
    mt5_terminal: string | null;
    trading_plan?: Partial<TradingPlan>; // {} = no plan
  };
  source: Source;
  platforms?: PlatformInfo[];
  terminals: { name: string; path: string }[];
  go_live_phrase: string;
}

export interface SetupCheck {
  capital: string;
  currency: string;
  hint: string | null;
  markets: { symbol: string; min_lots: string; min_risk: string; allowed_risk: string; ok: boolean }[];
}

export interface SimSummary {
  paths: number;
  p_target: number;
  p_target_range: [number, number];
  p_stop: number;
  p_timeout: number;
  ev: string;
  median: string;
  p5: string;
  p95: string;
  breakeven: number;
  base_rate: number | null;
  base_rate_n: number;
}

export interface Suggestion {
  text: string;
  p_target: number;
  ev: string;
  stop: string | null;
  target_profit: string | null;
  time_limit: string | null; // ISO duration
  direction: string | null;
}

export interface Plan {
  id: string;
  symbol: string;
  side: "buy" | "sell" | null;
  direction_reason: string;
  timeframe: string;
  entry: string;
  stop: string;
  target: string;
  lots: string;
  risk_money: string;
  reward_money: string;
  costs: string;
  margin: string;
  verdict: Verdict;
  reasons: string[];
  warnings: string[];
  suggestions: Suggestion[];
  sim: SimSummary | null;
  expires_at: string;
  confirmation: string;
  currency: string;
  venue: "live" | "paper";
  explain: Record<string, string>;
  chart?: string[]; // what the chart shows (T10): trend, nearest levels, recent events
  market?: string; // multi-timeframe summary sentence (T11)
  strategies?: StrategyView | null; // what the strategy library says right now (T12)
  recovery?: (Recovery & { max_risk: string }) | null;
}

/** Advice after a losing run: smaller trades until the loss is earned back. The user may ignore it. */
export interface Recovery {
  text: string;
  losses: number;
  to_recover: string;
  currency: string;
  normal_risk: number;
  advised_risk: number;
}

export interface StrategySignal {
  id: string;
  name: string;
  side: "buy" | "sell";
  grade: "strong" | "moderate" | "experimental";
  confidence: number;
  rationale: string[];
  entry: number;
  order_type: "market" | "limit" | "stop";
  stop: number | null;
  targets: number[];
  exit_plan: string;
  status: "draft" | "paper" | "approved" | "retired" | "control";
  p_win?: ProbEstimate | null; // T27: calibrated chance of a net win after costs
  skipped?: string | null; // T27: why the idea was skipped (cautious estimate below breakeven); T08: news pause
  news?: boolean; // the skip is a news pause, not the odds check
}

export interface ProbEstimate {
  point: number;
  low: number;
  high: number;
  n: number;
  method: "metalabel" | "baserate" | "montecarlo";
  breakeven_after_costs: number;
  band: string; // "50-60%"
  text: string; // band · similar setups · breakeven · method
}

export interface PriceRange {
  horizon: number;
  level: number;
  low: number;
  high: number;
  last_close: number;
  coverage: number | null; // how often past ranges held
  model: string;
  text: string;
}

export interface StrategyView {
  verdict: "trade" | "no_trade" | "none";
  side: "buy" | "sell" | null;
  confidence: number;
  p_win: number | null; // T27: the best kept idea's calibrated chance
  reason: string;
  signals: StrategySignal[];
  range?: PriceRange | null; // T27: expected range for the next 5 bars, never a direction
  picked?: { id: string; name: string; why: string[]; test: string; proven: boolean }; // automatic direction: the strategy it came from
}

export interface StrategyInfo {
  id: string;
  name: string;
  description: string;
  grade: "strong" | "moderate" | "experimental";
  family: string;
  kind: "strategy" | "filter" | "control";
  timeframes: string[];
  expectation: string;
  status: string;
  card: string;
}

export interface PositionRow {
  id: string;
  symbol: string;
  side: "buy" | "sell";
  lots: string;
  open_price: string;
  stop_loss: string | null;
  take_profit: string | null;
  price: string;
  pnl: string | null;
  to_stop: string | null;
  to_target: string | null;
  currency: string;
  venue: "live" | "paper";
  managed: boolean;
}

export interface WatchRow {
  symbol: string;
  bid: string;
  ask: string;
  change_pct: number | null;
  trend: "up" | "down" | "none";
  market?: string; // e.g. "Gold is in an uptrend on the daily chart, pulling back on the 4-hour, volatility high."
  tradeable?: boolean; // false = choppy or no clear direction: no trade
  next_event: { title: string; time_utc: string; impact: string } | null;
}

export interface OrderRow {
  client_order_id: string;
  state: string;
  intent: { symbol: string; side: "buy" | "sell"; lots: string; stop_loss: string | null; take_profit: string | null };
  approval_expires_at: string | null;
  warnings: string[];
}

export interface BacktestSummary {
  id: string;
  verdict: { level: "good" | "mixed" | "bad"; text: string };
  strategies: string[];
  names: string[];
  symbols: string[];
  timeframe: string;
  start: string;
  end: string;
  metrics: {
    total_return: number | null;
    max_drawdown: number | null;
    win_rate: number | null;
    trades: number | null;
    expectancy_r: number | null;
    cost_share: number | null;
    [k: string]: number | null;
  };
  benchmarks: { random?: { beaten_share: number | null; runs: number }; buy_and_hold?: { total_return: number | null } };
  report: string;
}

export interface ValidationItem {
  n: number;
  key: string;
  title: string;
  level: "green" | "amber" | "red";
  text: string;
  blocks: boolean;
}

export interface ValidationSummary {
  strategy: { id: string; name: string };
  symbols: string[];
  timeframe: string;
  start: string;
  end: string;
  status: "experimental" | "paper" | "approved" | "retired";
  verdict: { level: "good" | "mixed" | "bad"; text: string };
  items: ValidationItem[];
  params: Record<string, unknown>;
  numbers: { oos_return: number | null; oos_sharpe: number | null; trades: number | null; expectancy_r: number | null; dsr: number | null; pbo: number | null; trials: number | null; expected_sharpe: number | null };
  report: string;
  event_sensitive: boolean;
}

/** T14 validation record (GET /v1/validations), newest first. */
export interface ValidationRecord {
  key: string;
  strategy: string;
  status: string;
  symbols: string[];
  timeframe: string;
  validated_at: string;
}

/** T15 goal planner (POST /v1/goals). */
export interface Fan {
  days?: number[];
  trades?: number[];
  p5: number[];
  p25: number[];
  p50: number[];
  p75: number[];
  p95: number[];
}

export interface GoalNumber {
  key: string;
  label: string;
  value: number | [number, number];
  format: "pct" | "pct2" | "ret" | "ret_range" | "num";
  text: string; // one sentence saying what the number means
}

export interface GoalResult {
  source: { strategies: string[]; statuses: string[]; trades: number; per_day: number; expectancy_r: number; win_rate: number; payoff: number; kelly: number };
  sizing: { objective: string; risk: number | null; refused: boolean; reason: string; kelly: number; kelly_cap: number };
  risk: number;
  numbers: GoalNumber[];
  feasibility: { label: "Realistic" | "Ambitious" | "Aggressive" | "Unrealistic"; percentile: number; text: string };
  stress: { key: string; label: string; text: string }[];
  fan: Fan;
  histogram: { edges: number[]; counts: number[] };
  suggestions: { kind: string; text: string }[];
  sanity: { text: string; risk_needed: number; p_lose_half: number } | null;
  ruin: { risk: number; p_lose_half: number; median: number; fan: Fan; text: string }[];
  kelly_text: string;
  warnings: string[];
  disclaimer: string;
  currency: string;
}

/** T30 trade debrief (GET /v1/journal/debriefs). */
export interface Debrief {
  position_id: string;
  symbol: string;
  side: "buy" | "sell";
  venue: string;
  closed_at: string;
  net: string;
  r: number | null;
  outcome: "target" | "stop" | "closed";
  headline: string;
  plan_vs_reality: string;
  stop: string;
  market: string;
  snapshot: { entry: number | null; stop: number | null; target: number | null; exit: number | null; best_r: number | null; worst_r: number | null };
  lesson_id: string;
  lesson_title: string;
  lesson_text: string;
  flags: string[];
}

export interface LessonSummary {
  id: string;
  order: number;
  title: string;
  minutes: number;
  takeaway: string;
  done: boolean;
  score: number | null;
  unlocked: boolean;
  suggested: string | null;
}

export interface LessonFull {
  id: string;
  title: string;
  minutes: number;
  takeaway: string;
  body: string;
  quiz: { q: string; options: string[] }[];
}

export interface QuizResult {
  score: number;
  passed: boolean;
  results: { correct: boolean; answer: number; why: string }[];
}

export interface ChallengeRow {
  id: string;
  title: string;
  rules: string;
  goal: number;
  started: boolean;
  progress: number;
  done: boolean;
}

export interface CoachReport {
  trades: number;
  text: string;
  focus: string;
  lesson: string | null;
  lesson_title: string | null;
  flags: { kind: string; text: string; lesson: string | null }[];
}

// ---------------------------------------------------------------- T22 full dashboard

export interface HomeAccount {
  venue: "live" | "paper";
  account: string;
  currency: string;
  balance: string;
  equity: string;
  today_pnl: string;
  today_pct: number | null;
  open_positions: number;
  loss_limit: string;
  loss_limit_pct: number;
  loss_used: number;
  recovery?: Recovery | null;
}

export interface HomeData {
  accounts: HomeAccount[];
  mode: string;
  kill_switch: boolean;
  risk_per_trade: number;
}

export interface CalendarEvent {
  title: string;
  currency: string;
  time_utc: string;
  impact: "low" | "medium" | "high";
  actual: number | null;
  forecast: number | null;
  previous: number | null;
  unit: string;
  surprise_text: string | null;
  tier?: number;
  no_trade_from?: string | null; // T08: the window this event blocks new trades in
  no_trade_until?: string | null;
}

export interface NewsHeadline {
  id: string;
  title: string;
  source: string;
  sources: string[];
  url: string | null;
  published: string;
  category: string;
  importance: number;
  assets: string[];
  typical_reaction: { asset: string; direction: "up" | "down" }[]; // the usual reaction, never a prediction
  explanation: string;
  novelty: string;
  method: string;
}

export interface NewsShock {
  text: string;
  at: string;
  ret: number;
}

export interface NewsSettings {
  central_banks: boolean;
  gdelt: boolean;
  alpaca: boolean;
  massive: boolean;
  cryptopanic: boolean;
  ai_tagging: boolean;
  daily_ai_budget_usd: number;
  breaking_importance: number;
  pause_minutes: number;
  cut_intraday_risk: boolean;
  sensitive_window_hours: number;
}

export interface NewsStatus {
  sources: { name: string; last: string | null; error: string | null }[];
  notes: string[];
  tagger: string;
  ai_spent_today: number;
  ai_budget: number;
  tagger_note: string | null;
}

export interface MarketLayer {
  timeframe: string;
  role: string;
  label: string;
  direction: number;
  phase: number;
  volatility: string;
}

export interface MarketDetail {
  symbol: string;
  market: string;
  tradeable: boolean;
  layers: MarketLayer[];
  levels: string[];
  why: string[];
  unusual: string | null;
  last_event: CalendarEvent | null;
  next_event: CalendarEvent | null;
  headlines?: NewsHeadline[];
  shock?: NewsShock | null;
  upcoming?: CalendarEvent[]; // next 7 days, with no-trade windows
  paused?: string | null; // why new trades here are paused now (news), if they are
}

export interface ChartBar {
  time: number;
  open: number;
  high: number;
  low: number;
  close: number;
  forming?: boolean;
}

export interface ChartData {
  symbol: string;
  timeframe: string;
  digits: number;
  bars: ChartBar[];
  ema50: { time: number; value: number }[];
  ema200: { time: number; value: number }[];
  overlays: {
    boxes: { from: number; to: number; start: number; kind: string; text: string }[];
    lines: { price: number; start: number; end: number; kind: string; text: string }[];
    labels: { time: number; price: number; kind: string; direction: number; text: string }[];
  };
  markers: { time: number; side: "buy" | "sell"; name: string; entry: number; stop: number | null; targets: number[]; text: string; skipped: string | null }[];
  explain: { market: string; levels: string[]; chart: string[]; tradeable: boolean };
  strategies: StrategyView;
}

export interface Ticket {
  ok: boolean;
  stop: string;
  entry: string;
  target: string;
  stop_pips: string;
  budget: string;
  problem?: string;
  lots?: string;
  risk?: string;
  risk_pct?: number | null;
  per_pip?: string;
  notional?: string;
  notional_ccy?: string;
  margin?: string;
  costs?: string;
  reward?: string;
  r?: number;
  breakeven?: number;
  lines?: string[];
}

export type Idea = StrategySignal & { symbol: string; timeframe: string; market: string; currency: string; ticket: Ticket };

export interface IdeasData {
  ideas: Idea[];
  markets: number;
  cached: boolean;
  warning?: string | null; // "News calendar unavailable — check for events yourself."
}

// "Best trade now": advice only. `against` is empty when nothing speaks against the idea.
export type BestIdea = Idea & { against: string[]; cost_share: number | null; test: string | null };

export interface BestData {
  good: boolean;
  idea: BestIdea | null;
  setups: number;
  markets: number;
  warning: string | null;
}

export interface JournalTrade {
  position_id: string;
  symbol: string;
  side: "buy" | "sell";
  opened_at: string;
  closed_at: string;
  lots: string;
  entry: string;
  exit: string;
  planned_stop: string | null;
  planned_target: string | null;
  net: string;
  realised_r: string | null;
  strategy: string;
  tags: Record<string, string>;
  note: string | null;
}

// T18: copy-trading analysis
export interface TraderRow {
  id: string;
  name: string;
  verdict: "Copy" | "Watch" | "Avoid";
  score: number;
  source: string;
  currency: string;
  analysed_at: string;
  reason: string;
  months: number;
  trades: number;
  total_return: number;
  max_drawdown: number;
}

export interface DangerCheck {
  key: string;
  name: string;
  score: number;
  text: string;
  critical: boolean;
  measured: boolean;
  evidence: string[];
  level: "red" | "amber" | "green" | "unknown";
}

export interface TraderCard extends Pick<TraderRow, "id" | "name" | "verdict" | "score" | "source" | "currency" | "analysed_at"> {
  reasons: string[];
  gates: { key: string; label: string; ok: boolean }[];
  detectors: DangerCheck[];
  chart: { dates: string[]; equity: number[]; balance: number[] };
  copy: { share: number; text: string };
  screened: number;
  notes: string[];
  disclaimer: string;
  metrics: {
    months: number; trades: number; open_trades: number; total_return: number; max_drawdown: number; dsr: number; win_rate: number;
    profit_factor: number | null; sharpe: number | null; max_leverage: number; net_profit: number; monthly_returns: Record<string, number>;
  };
}

/** T19: a trader followed in the paper account. Money as strings. */
export interface CopyEvent {
  at: string;
  kind: "copied" | "skipped" | "changed" | "closed" | "status";
  text: string;
  symbol: string;
  trader_price: string | null;
  our_price: string | null;
  cost: string | null;
}

export interface CopyRow {
  id: string;
  name: string;
  trader_id: string;
  status: "active" | "paused" | "stopped";
  reason: string;
  trouble: string;
  started: string;
  currency: string;
  money: string;
  result: string;
  finished_result: string;
  trader_result: string;
  slippage: string;
  copied: number;
  skipped: number;
  open: number;
  warnings: string[];
  watch: string;
  settings: { allocation: string; mode: string };
  events: CopyEvent[];
}

/** T25: version, last system check and whether orders are held back. */
export interface SystemInfo {
  version: string;
  data_folder: string | null;
  check: { ok: boolean; at: string; note: string; stages: { id: string; name: string; status: "pass" | "warn" | "fail"; detail: string }[] } | null;
  orders_held: string[];
  restore_waiting: boolean;
  crash_reports: number;
  crash_folder: string | null;
}

/** T26: the checklist before real money, phone alerts and the strategies that run by themselves. */
export interface GoLiveView {
  items: { id: string; name: string; done: boolean; detail: string }[];
  ready: boolean;
  real_money: boolean;
  demo: boolean;
  broker: string | null;
  afterwards: string[];
  shadow: { trades: number; refused: number; average_worse_r: number | null; reasons: string[]; text: string } | null;
}

export interface AlertsView {
  channels: { id: string; label: string }[];
  confirmed: boolean;
  quiet_start: string | null;
  quiet_end: string | null;
  tz: string;
  held: number;
}

export interface AutopilotView {
  demo?: { on: boolean; available: boolean; mode: string }; // may strategies that are not approved trade the demo account?
  running: { key: string; strategy: string; name: string; symbol: string; timeframe: string; approved: boolean; last: string }[];
  choices: { id: string; name: string; timeframes: string[]; markets: string[] }[];
}
