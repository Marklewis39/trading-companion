from pathlib import Path

import pytest

import app
from app.config import AppConfig, ConfigError, load_config


def test_package_imports() -> None:
    assert app.__version__


def test_defaults_without_file() -> None:
    cfg = load_config(None)
    assert isinstance(cfg, AppConfig)
    assert str(cfg.risk.risk_per_trade) == "0.005"
    assert cfg.default_autonomy == "paper"


def test_valid_file(tmp_path: Path) -> None:
    p = tmp_path / "config.toml"
    p.write_text('account_currency = "EUR"\n[risk]\nrisk_per_trade = "0.01"\n', encoding="utf-8")
    cfg = load_config(p)
    assert cfg.account_currency == "EUR"
    assert str(cfg.risk.risk_per_trade) == "0.01"


def test_risk_above_hard_cap_gives_plain_error(tmp_path: Path) -> None:
    p = tmp_path / "config.toml"
    p.write_text('[risk]\nrisk_per_trade = "0.05"\n', encoding="utf-8")
    with pytest.raises(ConfigError, match="hard cap"):
        load_config(p)


def test_unknown_key_is_reported(tmp_path: Path) -> None:
    p = tmp_path / "config.toml"
    p.write_text("riskk = 1\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="riskk"):
        load_config(p)
