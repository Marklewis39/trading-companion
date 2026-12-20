"""Application configuration loaded from ``config.toml`` (non-secret settings only).

Secrets (API keys, passwords) never live here; they go to the OS keychain (T21).
"""

from __future__ import annotations

import os
import tomllib
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .domain.permissions import AutonomyLevel
from .domain.risk import RiskSettings


def default_data_dir() -> Path:
    """~/.trading-companion (outside OneDrive), or $TC_HOME.

    Not %LOCALAPPDATA%: Windows gives packaged apps (the Claude desktop app, Store apps) a private copy of that
    folder, so the core started from one program would not see the data written by another.
    """
    home = os.environ.get("TC_HOME")
    return Path(home) if home else Path.home() / ".trading-companion"


class PaperSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    starting_balance: float = Field(default=10_000, gt=0)
    currency: str = "USD"
    leverage: int = Field(default=30, ge=1, le=1000)
    stop_out_level_pct: float = Field(default=50, gt=0, lt=100)


class AppConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    data_dir: Path = Field(default_factory=default_data_dir)
    account_currency: str = "USD"
    default_autonomy: AutonomyLevel = AutonomyLevel.PAPER
    risk: RiskSettings = Field(default_factory=RiskSettings)
    paper: PaperSettings = Field(default_factory=PaperSettings)


class ConfigError(Exception):
    """Raised with a plain-language message when config.toml is invalid."""


def load_config(path: Path | None = None) -> AppConfig:
    """Load ``config.toml``; missing file means all defaults."""
    if path is None or not path.exists():
        return AppConfig()
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{path.name} is not valid TOML: {e}") from e
    try:
        return AppConfig.model_validate(raw)
    except ValidationError as e:
        lines = [f"Problems in {path.name}:"]
        for err in e.errors():
            where = ".".join(str(p) for p in err["loc"]) or "(top level)"
            lines.append(f"  - {where}: {err['msg']}")
        raise ConfigError("\n".join(lines)) from e
