from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from app.bridges.overlay import OverlayWriter, file_name, payload
from app.domain import Side, TradePlanRequest
from app.news.events import EconomicEvent, Impact
from app.planner.planner import SimSummary, TradePlan, Verdict

NOW = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)


def plan() -> TradePlan:
    req = TradePlanRequest(
        symbol="XAUUSD.m", capital=Decimal(1000), target_profit=Decimal(20), time_limit=timedelta(hours=8)
    )
    sim = SimSummary(paths=1000, p_target=0.4567, p_target_range=(0.44, 0.47), p_stop=0.41, p_timeout=0.13, ev=Decimal("-0.9"),
                     median=Decimal(0), p5=Decimal(-25), p95=Decimal(24), hold_bars=10, breakeven=0.5)  # fmt: skip
    return TradePlan(created_at=NOW, expires_at=NOW + timedelta(minutes=2), request=req, symbol="XAUUSD.m", side=Side.BUY,
                     direction_reason="trend", timeframe="M15", entry=Decimal("2412.30"), stop=Decimal("2404.10"),
                     target=Decimal("2420.50"), lots=Decimal("0.03"), risk_money=Decimal("24.60"), reward_money=Decimal("24.10"),
                     costs=Decimal("0.75"), margin=Decimal(72), stop_basis="structure", realism=0.5, verdict=Verdict.CAUTION,
                     reasons=[], sim=sim)  # fmt: skip


def cpi() -> EconomicEvent:
    return EconomicEvent(source="t", value_id="1", event_id="cpi", time_utc=NOW + timedelta(hours=4, minutes=30), country="US",
                         currency="USD", title="CPI m/m", impact=Impact.HIGH)  # fmt: skip


def test_payload_matches_the_indicator_format() -> None:
    body = payload("XAUUSD.m", plan(), currency="USD", now=NOW, next_event=cpi(),
                   zones=[{"from": 2398.5, "to": 2401.0, "kind": "support"}])  # fmt: skip
    assert body["v"] == 1 and body["updated_utc"] == "2026-12-14T09:00:00+00:00"
    assert body["plan"] == {"side": "buy", "entry": 2412.3, "stop": 2404.1, "target": 2420.5, "lots": 0.03, "risk_money": 24.6,
                            "reward_money": 24.1, "currency": "USD", "verdict": "caution", "p_target": 0.457,
                            "expires_utc": "2026-12-14T09:02:00+00:00"}  # fmt: skip
    assert body["next_event"] == {
        "time_utc": "2026-12-14T13:30:00+00:00",
        "title": "CPI m/m",
        "currency": "USD",
    }
    assert payload("XAUUSD.m", None, currency="USD", now=NOW)["plan"] is None


def test_file_name_has_login_and_broker_symbol() -> None:
    assert file_name("51234567", "XAUUSD.m") == "51234567_XAUUSD.m.json"
    assert file_name("1", "BTC/USD") == "1_BTC_USD.json"  # same rule as SafeName() in the indicator
    assert file_name("1", "..\\evil") == "1_.._evil.json"  # no path separators survive


def test_atomic_throttled_writes_and_clear(tmp_path: Path) -> None:
    t = [0.0]
    w = OverlayWriter("51234567", folder=tmp_path, clock=lambda: t[0])
    b1 = payload("XAUUSD.m", plan(), currency="USD", now=NOW)
    assert w.write(b1)
    f = tmp_path / "51234567_XAUUSD.m.json"
    raw = f.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf") and b"\n" not in raw  # UTF-8 without BOM, one line
    assert json.loads(raw)["plan"]["verdict"] == "caution"
    b2 = payload("XAUUSD.m", None, currency="USD", now=NOW)
    t[0] = 0.4
    assert not w.write(b2)  # inside the 1-second window: held
    assert json.loads(f.read_text(encoding="utf-8"))["plan"] is not None
    assert w.flush() == 0
    t[0] = 1.1
    assert w.flush() == 1 and json.loads(f.read_text(encoding="utf-8"))["plan"] is None
    assert not list(tmp_path.glob("*.tmp"))
    w.clear("XAUUSD.m")
    assert not f.exists()


def test_indicator_source_follows_the_safety_rules() -> None:
    src = (
        Path(__file__).resolve().parents[3]
        / "bridges"
        / "mt5"
        / "MQL5"
        / "Indicators"
        / "CompanionOverlay.mq5"
    ).read_text(encoding="utf-8")
    assert "#property indicator_chart_window" in src
    for banned in ("OrderSend", "CTrade", "#import", "WebRequest", "SocketCreate"):
        assert banned not in src, banned  # cannot trade, no DLLs, no network
    assert "ObjectsDeleteAll(0, PFX)" in src and '#define PFX "CMP_"' in src
    assert "FILE_COMMON" in src and "ACCOUNT_LOGIN" in src
