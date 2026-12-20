from __future__ import annotations

import pytest


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--run-mt5",
        action="store_true",
        default=False,
        help="run tests against the MetaTrader 5 terminal on this PC (DEMO accounts only for trading tests)",
    )
    parser.addoption(
        "--run-network", action="store_true", default=False, help="run tests that use the internet"
    )


@pytest.fixture(autouse=True)
def _private_data_home(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests never write to the real ~/.trading-companion (lab registry, journal, settings)."""
    monkeypatch.setenv("TC_HOME", str(tmp_path_factory.getbasetemp() / "tc_home"))


@pytest.fixture(autouse=True)
def _no_real_mt5_files(request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory,
                       monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    """Unit tests never read the user's real MT5 calendar export (it would make news windows depend on the day);
    the opt-in MT5 tests do."""
    if "mt5" not in request.keywords:
        folder = tmp_path_factory.getbasetemp() / "mt5_common_files"
        folder.mkdir(exist_ok=True)
        monkeypatch.setenv("TC_MT5_FILES", str(folder))


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    gates = {"mt5": "--run-mt5", "network": "--run-network"}
    for marker, option in gates.items():
        if config.getoption(option):
            continue
        skip = pytest.mark.skip(reason=f"opt-in test: use {option}")
        for item in items:
            if marker in item.keywords:
                item.add_marker(skip)
