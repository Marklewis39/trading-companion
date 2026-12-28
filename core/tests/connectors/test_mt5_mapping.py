"""MT5 mapping and server-time tests (no terminal needed)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace as NS
from typing import Any, ClassVar

import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.api.glue import PlanError, PlanService
from app.connectors.mt5 import mapping as m
from app.connectors.mt5.server_time import ServerClock, ny_close_offset
from app.data.sessions import EXCHANGE_FOR_INDEX
from app.domain import AssetClass, CloseReason, DealKind, ErrorCode, SwapMode, SymbolSpec, canonical_symbol
from app.news.mapping import InstrumentMap
from app.risk.correlation import Correlations
from tests.connectors.fake_mt5 import eurusd_info, gold_info
from tests.factories import xauusd


def utc(*a: int) -> datetime:
    return datetime(*a, tzinfo=UTC)  # type: ignore[misc]


def server(*a: int) -> float:
    """Server wall-clock time, encoded the MT5 way (as if it were UTC)."""
    return utc(*a).timestamp()


# ---------------------------------------------------------------- server time and DST


def test_ny_close_offset_is_plus2_winter_plus3_summer() -> None:
    assert ny_close_offset(utc(2026, 12, 8, 12)) == timedelta(hours=2)
    assert ny_close_offset(utc(2026, 7, 8, 12)) == timedelta(hours=3)


@pytest.mark.parametrize(
    ("wall", "expected"),
    [
        ((2026, 3, 6, 12), (2026, 3, 6, 10)),  # Friday before US clocks change (8 March 2026): GMT+2
        ((2026, 3, 10, 12), (2026, 3, 10, 9)),  # Tuesday after: GMT+3
        ((2026, 10, 30, 12), (2026, 10, 30, 9)),  # before US clocks go back (1 November 2026): GMT+3
        ((2026, 11, 3, 12), (2026, 11, 3, 10)),  # after: GMT+2
    ],
)
def test_bars_convert_correctly_across_dst(wall: tuple[int, ...], expected: tuple[int, ...]) -> None:
    assert ServerClock().to_utc(server(*wall)) == utc(*expected)


@given(st.datetimes(min_value=datetime(2020, 1, 1), max_value=datetime(2030, 1, 1)))  # noqa: DTZ001
def test_utc_round_trips_through_server_time(naive: datetime) -> None:
    t = naive.replace(tzinfo=UTC, microsecond=0)
    clock = ServerClock()
    assert clock.to_utc(clock.to_server_epoch(t)) == t


def test_detects_ny_close_fixed_offset_and_stale_ticks() -> None:
    now = utc(2026, 12, 8, 10)
    ny = ServerClock.detect(now.timestamp() + 7200 - 3, now)
    assert ny.mode == "ny_close" and ny.verified
    gmt = ServerClock.detect(now.timestamp() - 1, now)  # a broker on plain GMT
    assert gmt.mode == "fixed" and gmt.fixed_offset == timedelta(0)
    assert gmt.to_utc(server(2026, 7, 1, 12)) == utc(2026, 7, 1, 12)
    stale = ServerClock.detect(now.timestamp() + 7200 - 3 * 3600 - 777, now)  # last tick hours ago
    assert stale.mode == "ny_close" and not stale.verified


# ---------------------------------------------------------------- symbols


@pytest.mark.parametrize(
    ("raw", "canon"),
    [
        ("XAUUSDm", "XAUUSD"),
        ("GOLD#", "XAUUSD"),
        ("EURUSDc", "EURUSD"),
        ("EURUSD.r", "EURUSD"),
        ("US30m", "US30"),
        ("US30.cash", "US30"),
        ("USTEC", "NAS100"),
        ("USA30", "US30"),
        ("USA500", "US500"),
        ("USA100", "NAS100"),
        ("USA500.F", "US500"),
        ("JPN225", "JP225"),
        ("DE40", "GER40"),
        ("XTIUSD", "USOIL"),
    ],
)
def test_broker_suffixes_and_aliases(raw: str, canon: str) -> None:
    assert canonical_symbol(raw) == canon


def test_hfm_index_names_share_risk_news_and_holidays() -> None:
    """HFM says USA30, not US30: unknown names once counted as unrelated markets, with no US news pause."""
    assert Correlations().rho("USA30", "USA500") == Correlations().rho("US30", "US500") > 0.8
    assert all(InstrumentMap().affects("USD", s) for s in ("USA30", "USA500", "USA100"))
    assert all(canonical_symbol(s) in EXCHANGE_FOR_INDEX for s in ("USA30", "USA500", "USA100", "JPN225"))


async def test_a_market_is_found_under_the_brokers_other_name() -> None:
    class Broker:
        async def list_symbols(self) -> list[SymbolSpec]:
            return [xauusd(), xauusd().model_copy(update={"symbol": "USA30", "canonical": "US30"})]

    svc = NS(_names={})
    assert await PlanService.resolve(svc, Broker(), "US30") == "USA30"  # type: ignore[arg-type]
    assert svc._names == {"US30": "USA30"}
    with pytest.raises(PlanError):
        await PlanService.resolve(svc, Broker(), "US500")  # type: ignore[arg-type]


async def test_a_switched_off_name_gives_way_to_the_tradable_one() -> None:
    """HFM lists EURUSD but takes trades only on EURUSD.Z."""
    off = xauusd().model_copy(update={"symbol": "XAUUSD", "canonical": "XAUUSD", "tradable": False})
    on = off.model_copy(update={"symbol": "XAUUSD.Z", "tradable": True})

    class Broker:
        shown: ClassVar[list[SymbolSpec]] = [off, on]

        async def list_symbols(self) -> list[SymbolSpec]:
            return self.shown

    svc = NS(_names={})
    for asked in ("XAUUSD", "XAUUSD.Z", "XAU/USD", "GOLD"):
        assert await PlanService.resolve(svc, Broker(), asked) == "XAUUSD.Z"  # type: ignore[arg-type]
    Broker.shown = [off]  # the tradable one is hidden in Market Watch: still found, so its chart opens
    assert await PlanService.resolve(svc, Broker(), "XAUUSD") == "XAUUSD"  # type: ignore[arg-type]


@pytest.mark.parametrize(("mode", "ok"), [(0, False), (1, True), (2, True), (3, False), (4, True)])
def test_spec_says_whether_the_broker_takes_new_trades(mode: int, ok: bool) -> None:
    assert m.symbol_spec(eurusd_info(trade_mode=mode), account_ccy="USD").tradable is ok


def test_eurusd_spec_from_symbol_info() -> None:
    spec = m.symbol_spec(
        eurusd_info(), account_ccy="USD", margin_one_lot=1080.12, price=1.08012, leverage=100
    )
    assert spec.canonical == "EURUSD" and spec.asset_class is AssetClass.FX
    assert spec.tick_size == Decimal("0.00001") and spec.tick_value == Decimal("1.0")
    assert spec.lot_step == Decimal("0.01")
    assert spec.margin_rate == Decimal("0.01")
    assert spec.swap_mode is SwapMode.POINTS
    assert spec.swap_triple_weekday == 2  # MQL Wednesday (3) -> Python Wednesday (2)


@pytest.mark.parametrize(
    ("kw", "account", "want"),
    [
        # HFM's US and German indices: money per lot per night, in the margin currency
        (
            dict(swap_mode=3, currency_margin="USD", currency_profit="USD", trade_tick_value=0.01),
            "USD",
            -1.57,
        ),
        (
            dict(swap_mode=3, currency_margin="EUR", currency_profit="EUR", trade_tick_value=0.011),
            "USD",
            -1.727,
        ),
        (dict(swap_mode=2, currency_base="USD", trade_tick_value=0.01), "USD", -1.57),
        # 1.57% a year of a 7,200 dollar position
        (dict(swap_mode=5, trade_tick_value=0.01), "USD", -0.314),
    ],
)
def test_other_overnight_fee_types_become_account_money(
    kw: dict[str, Any], account: str, want: float
) -> None:
    base = dict(name="USA500", trade_contract_size=1.0, swap_long=-1.57, swap_short=0.0)
    info = gold_info(**(base | kw))
    spec = m.symbol_spec(info, account_ccy=account, leverage=100, price=7200.0)
    assert spec.swap_mode is SwapMode.MONEY and float(spec.swap_long) == pytest.approx(want)


def test_an_unknown_overnight_fee_type_is_logged(caplog: pytest.LogCaptureFixture) -> None:
    spec = m.symbol_spec(gold_info(swap_mode=8), account_ccy="USD", leverage=100)
    assert spec.swap_mode is SwapMode.NONE and "overnight fee type 8" in caplog.text


def test_cent_account_converts_tick_value_and_swaps() -> None:
    ccy, div = m.detect_money("USC")
    assert (ccy, div) == ("USD", 100)
    spec = m.symbol_spec(gold_info(), account_ccy=ccy, money_divisor=div, leverage=100)
    assert spec.tick_value == Decimal("0.01")
    assert spec.swap_mode is SwapMode.MONEY and spec.swap_long == Decimal("-0.45")
    assert spec.margin_rate == Decimal("0.01")  # no margin quote: falls back to 1/leverage


def test_cent_detection_from_server_name() -> None:
    assert m.detect_money("USD", "HFMarketsSV-Cent") == ("USD", 100)
    assert m.detect_money("USD", "HFMarketsGlobal-Demo") == ("USD", 1)


@pytest.mark.parametrize(
    ("info", "expected"),
    [
        (gold_info(), AssetClass.METAL),
        (
            eurusd_info(name="BTCUSD", currency_base="BTC", path="Crypto\\BTCUSD", trade_calc_mode=2),
            AssetClass.CRYPTO_CFD,
        ),
        (
            eurusd_info(name="US30", currency_base="USD", path="Indices\\US30", trade_calc_mode=3),
            AssetClass.INDEX,
        ),
        (
            eurusd_info(name="USOIL", currency_base="USD", path="Energies\\USOIL", trade_calc_mode=2),
            AssetClass.ENERGY,
        ),
        (
            eurusd_info(name="AAPL", currency_base="AAPL", path="Stocks\\US\\AAPL", trade_calc_mode=2),
            AssetClass.STOCK,
        ),
    ],
)
def test_asset_classification(info: NS, expected: AssetClass) -> None:
    assert m.classify(info) is expected


def test_missing_tick_value_is_an_error() -> None:
    with pytest.raises(ValueError, match="tick size/value"):
        m.symbol_spec(eurusd_info(trade_tick_value=0.0), account_ccy="USD")


# ---------------------------------------------------------------- trading helpers


def test_retcodes_map_to_plain_errors() -> None:
    assert m.retcode_error(10019)[0] is ErrorCode.INSUFFICIENT_MARGIN
    code, msg = m.retcode_error(10027)
    assert code is ErrorCode.PERMISSION_DENIED and "Algo Trading" in msg
    code, msg = m.retcode_error(99999, "weird")
    assert code is ErrorCode.UNKNOWN and "weird" in msg


def test_order_tag_is_short_stable_and_survives_truncation() -> None:
    tag = m.order_tag("0192f1d2-aaaa-7bbb-8ccc-1234567890ab")
    assert tag == m.order_tag("0192f1d2-aaaa-7bbb-8ccc-1234567890ab")
    assert len(tag) <= 31 and tag.startswith("tc")
    assert m.tag_matches(tag[:16], tag)
    assert not m.tag_matches(tag[:5], tag)
    assert not m.tag_matches("", tag)


def test_filling_mode_choice() -> None:
    assert m.filling_mode(3, pending=False) == m.ORDER_FILLING_FOK
    assert m.filling_mode(2, pending=False) == m.ORDER_FILLING_IOC
    assert m.filling_mode(0, pending=False) == m.ORDER_FILLING_RETURN
    assert m.filling_mode(3, pending=True) == m.ORDER_FILLING_RETURN


def _deal(**kw: object) -> NS:
    base: dict[str, object] = dict(
        ticket=5, order=4, position_id=3, symbol="EURUSD", type=m.DEAL_TYPE_SELL, entry=m.DEAL_ENTRY_OUT,
        volume=0.1, price=1.079, profit=-1050.0, commission=-70.0, swap=-15.0, fee=0.0,
        reason=m.DEAL_REASON_SL, time=int(server(2026, 12, 8, 12)), time_msc=0, comment="",
    )  # fmt: skip
    base.update(kw)
    return NS(**base)


def test_deal_mapping_with_cent_divisor_and_reason() -> None:
    d = m.deal_from(_deal(), ServerClock(), 5, 100)
    assert d is not None and d.kind is DealKind.EXIT and d.reason is CloseReason.STOP_LOSS
    assert d.profit == Decimal("-10.5") and d.commission == Decimal("-0.7") and d.swap == Decimal("-0.15")
    assert d.time == utc(2026, 12, 8, 10)
    assert d.net == Decimal("-11.35")


def test_balance_deals_are_ignored_and_commission_deals_kept() -> None:
    assert m.deal_from(_deal(type=2), ServerClock(), 5, 1) is None  # deposit
    c = m.deal_from(_deal(type=7, profit=-3.5, commission=0.0), ServerClock(), 5, 1)
    assert c is not None and c.kind is DealKind.COMMISSION and c.commission == Decimal("-3.5")
