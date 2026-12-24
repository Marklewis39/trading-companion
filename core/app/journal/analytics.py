"""Journal analytics and the plain-language weekly review (T20).

Slicing by a tag that looks good is only a HYPOTHESIS: it must pass the validation lab (T14) before it changes a
live strategy (data-snooping control)."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from decimal import Decimal

from .trades import SignalRecord, TradeRecord

STOP_DISCIPLINE_R = Decimal("-1.1")
MIN_GROUP = 5  # fewer trades than this: too few to say anything


@dataclass(frozen=True)
class GroupStats:
    key: str
    n: int
    wins: int
    net: Decimal
    expectancy_r: Decimal | None
    avg_win_r: Decimal | None
    avg_loss_r: Decimal | None

    @property
    def win_rate(self) -> float:
        return self.wins / self.n if self.n else 0.0


def _mean(xs: Sequence[Decimal]) -> Decimal | None:
    return sum(xs, Decimal(0)) / len(xs) if xs else None


def stats(trades: Sequence[TradeRecord], key: str = "all") -> GroupStats:
    rs = [t.realised_r for t in trades if t.realised_r is not None]
    return GroupStats(
        key=key,
        n=len(trades),
        wins=sum(1 for t in trades if t.net > 0),
        net=sum((t.net for t in trades), Decimal(0)),
        expectancy_r=_mean(rs),
        avg_win_r=_mean([r for r in rs if r > 0]),
        avg_loss_r=_mean([r for r in rs if r <= 0]),
    )


GROUPS: dict[str, Callable[[TradeRecord], str]] = {
    "strategy": lambda t: t.strategy,
    "symbol": lambda t: t.symbol,
    "session": lambda t: t.session or "unknown",
    "weekday": lambda t: t.weekday,
    "regime": lambda t: t.regime or "unknown",
}


def by(trades: Sequence[TradeRecord], group: str) -> list[GroupStats]:
    """Stats per strategy / symbol / session / weekday / regime, or per ``tag:<name>``."""
    fn: Callable[[TradeRecord], str]
    if group.startswith("tag:"):
        name = group[4:]
        fn = lambda t: t.tags.get(name, "untagged")  # noqa: E731
    else:
        fn = GROUPS[group]
    buckets: dict[str, list[TradeRecord]] = defaultdict(list)
    for t in trades:
        buckets[fn(t)].append(t)
    return sorted((stats(v, k) for k, v in buckets.items()), key=lambda g: g.net, reverse=True)


def r_distribution(trades: Sequence[TradeRecord]) -> dict[str, int]:
    bins: Counter[str] = Counter()
    for t in trades:
        r = t.realised_r
        if r is None:
            continue
        b = (
            "< -2R"
            if r < -2
            else "-2..-1R"
            if r < -1
            else "-1..0R"
            if r < 0
            else "0..1R"
            if r < 1
            else "1..2R"
            if r < 2
            else "> 2R"
        )
        bins[b] += 1
    return dict(bins)


def stop_discipline(trades: Sequence[TradeRecord]) -> list[TradeRecord]:
    """Trades that lost more than planned (worse than −1.1R): stop not honoured, or slippage."""
    return [t for t in trades if t.realised_r is not None and t.realised_r < STOP_DISCIPLINE_R]


def green_but_bad(trades: Sequence[TradeRecord]) -> list[TradeRecord]:
    """Won a little although the plan aimed for 2R or more (closed far too early)."""
    return [t for t in trades if t.realised_r is not None and t.planned_r is not None
            and Decimal(0) < t.realised_r < Decimal("0.5") and t.planned_r >= 2]  # fmt: skip


def reject_reasons(signals: Sequence[SignalRecord], top: int = 5) -> list[tuple[str, int]]:
    c: Counter[str] = Counter()
    for s in signals:
        if not s.taken:
            for r in s.reasons:
                c[_reason_family(r)] += 1
    return c.most_common(top)


def _reason_family(text: str) -> str:
    """Group reason texts that differ only in numbers: 'Spread 0.0004 is more than…' → 'Spread is more than…'."""
    words = [w for w in text.split() if not any(ch.isdigit() for ch in w)]
    return " ".join(words[:8])


def missed_winners(signals: Sequence[SignalRecord]) -> list[SignalRecord]:
    return [s for s in signals if not s.taken and s.outcome_if_taken == "target"]


def weekly_review(trades: Sequence[TradeRecord], signals: Sequence[SignalRecord] = ()) -> str:
    """A short plain-language summary. Never claims a pattern from fewer than 5 trades."""
    if not trades:
        lines = ["No trades closed this week."]
    else:
        s = stats(trades)
        exp = f", average {s.expectancy_r:+.2f}R per trade" if s.expectancy_r is not None else ""
        n_text = "1 trade" if s.n == 1 else f"{s.n} trades"
        won = "1 winner" if s.wins == 1 else f"{s.wins} winners"
        lines = [f"{n_text} closed: {won} ({s.win_rate:.0%}), net {s.net:+.2f}{exp}."]
        for group, label in (("strategy", "strategy"), ("symbol", "market"), ("session", "session")):
            gs = [g for g in by(trades, group) if g.n >= MIN_GROUP]
            if len(gs) >= 2:
                best, worst = gs[0], gs[-1]
                lines.append(f"Best {label}: {best.key} (net {best.net:+.2f} over {best.n} trades); "
                             f"weakest: {worst.key} (net {worst.net:+.2f} over {worst.n}).")  # fmt: skip
        manual_after_loss = _manual_after_losses(trades)
        if len(manual_after_loss) >= MIN_GROUP:
            m = stats(manual_after_loss)
            if m.net < 0:
                lines.append(
                    f"Your manual trades right after a loss lost {m.net:+.2f} over {m.n} trades: consider a pause after losses."
                )
        bad = stop_discipline(trades)
        if bad:
            lines.append(
                f"{len(bad)} trade{'s' if len(bad) != 1 else ''} lost more than planned (worse than -1.1R): check stops and slippage."
            )
        early = green_but_bad(trades)
        if early:
            lines.append(
                f"{len(early)} winning trade{'s' if len(early) != 1 else ''} closed far below plan (under 0.5R while aiming for 2R+)."
            )
    reasons = reject_reasons(signals)
    if reasons:
        lines.append("Why I said no: " + ", ".join(f"{r} x{n}" for r, n in reasons) + ".")
    missed = missed_winners(signals)
    avoided = sum(1 for s in signals if not s.taken and s.outcome_if_taken == "stop")
    if missed or avoided:
        lines.append(f"{len(missed)} skipped idea{'s' if len(missed) != 1 else ''} would have reached the target and "
                     f"{avoided} would have hit the stop first. "
                     "Rule changes still have to pass the validation lab.")  # fmt: skip
    if trades and len(trades) < 20:
        lines.append(
            "With fewer than 20 trades these results are mostly luck; don't change rules because of them."
        )
    return "\n".join(lines)


def _manual_after_losses(trades: Sequence[TradeRecord]) -> list[TradeRecord]:
    out = []
    prev_loss = False
    for t in sorted(trades, key=lambda x: x.opened_at):
        if prev_loss and t.strategy == "manual":
            out.append(t)
        prev_loss = t.net < 0
    return out
