"""History store: Parquet files partitioned ``source / symbol / timeframe / year`` plus a manifest.

- Each source is its own partition and sources are never silently mixed (a stitched series is stored
  under its own explicit source name, e.g. ``stitched-mt5+dukascopy``).
- Writes merge with what is stored (same ``ts_open`` → the newer row wins) and replace files atomically,
  so an interrupted download never corrupts data and simply resumes on the next run.
- The manifest records provenance for every partition: rows, first/last bar, download time and SHA-256
  of the file. Backtest trials (T14) reference these hashes.
- DuckDB can query everything with SQL (``BarStore.sql``).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pandas as pd

from app.domain import Timeframe

from .frames import empty_frame, normalize

_UNSAFE = re.compile(r"[^A-Za-z0-9._-]")


def safe_name(symbol: str) -> str:
    """File-system-safe, reversible name: 'BTC/USDT:USDT' → 'BTC~2FUSDT~3AUSDT'."""
    return _UNSAFE.sub(lambda m: f"~{ord(m.group()):02X}", symbol)


def unsafe_name(name: str) -> str:
    return re.sub(r"~([0-9A-F]{2})", lambda m: chr(int(m.group(1), 16)), name)


@dataclass(frozen=True)
class DatasetKey:
    source: str
    symbol: str
    timeframe: Timeframe

    def __str__(self) -> str:
        return f"{self.source}/{self.symbol}/{self.timeframe.value}"


class BarStore:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.bars_dir = root / "bars"
        self.manifest_path = root / "manifest.json"
        self.bars_dir.mkdir(parents=True, exist_ok=True)
        self._manifest: dict[str, Any] = (
            json.loads(self.manifest_path.read_text(encoding="utf-8")) if self.manifest_path.exists() else {}
        )

    # ---------------------------------------------------------------- paths

    def _dir(self, key: DatasetKey) -> Path:
        return self.bars_dir / safe_name(key.source) / safe_name(key.symbol) / key.timeframe.value

    def _file(self, key: DatasetKey, year: int) -> Path:
        return self._dir(key) / f"{year}.parquet"

    def datasets(self) -> list[DatasetKey]:
        out = []
        for src in sorted(p for p in self.bars_dir.iterdir() if p.is_dir()):
            for sym in sorted(p for p in src.iterdir() if p.is_dir()):
                for tf in sorted(p for p in sym.iterdir() if p.is_dir()):
                    if any(tf.glob("*.parquet")) and tf.name in Timeframe.__members__:
                        out.append(
                            DatasetKey(unsafe_name(src.name), unsafe_name(sym.name), Timeframe(tf.name))
                        )
        return out

    def years(self, key: DatasetKey) -> list[int]:
        d = self._dir(key)
        return sorted(int(p.stem) for p in d.glob("*.parquet")) if d.exists() else []

    # ---------------------------------------------------------------- write

    def write(self, key: DatasetKey, df: pd.DataFrame, *, note: str = "") -> int:
        """Merge bars into the store. Returns the number of rows that were new or changed."""
        if df.empty:
            return 0
        df = normalize(df)
        df = df[df["complete"]]  # forming bars are never stored
        changed = 0
        for year, part in df.groupby(df["ts_open"].dt.year):
            path = self._file(key, int(year))
            old = pd.read_parquet(path) if path.exists() else empty_frame()
            merged = normalize(pd.concat([old, part], ignore_index=True))
            merged = merged.drop_duplicates("ts_open", keep="last").reset_index(drop=True)
            before = len(old)
            changed += len(merged) - before + _changed_rows(old, merged)
            self._atomic_write(path, merged)
            self._record(key, int(year), path, merged, note)
        self._save_manifest()
        return changed

    def _atomic_write(self, path: Path, df: pd.DataFrame) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".parquet.tmp")
        df.to_parquet(tmp, index=False, compression="zstd")
        os.replace(tmp, path)

    def _record(self, key: DatasetKey, year: int, path: Path, df: pd.DataFrame, note: str) -> None:
        entry = self._manifest.setdefault(
            str(key), {"source": key.source, "symbol": key.symbol, "partitions": {}}
        )
        entry["timeframe"] = key.timeframe.value
        entry["partitions"][str(year)] = {
            "rows": len(df),
            "first": df["ts_open"].iloc[0].isoformat(),
            "last": df["ts_open"].iloc[-1].isoformat(),
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "downloaded_at": datetime.now(UTC).isoformat(timespec="seconds"),
            **({"note": note} if note else {}),
        }

    def _save_manifest(self) -> None:
        tmp = self.manifest_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self._manifest, indent=1, sort_keys=True), encoding="utf-8")
        os.replace(tmp, self.manifest_path)

    def annotate(self, key: DatasetKey, field: str, value: Any) -> None:
        """Attach metadata to a dataset (stitch reports, quality summaries, detected server offsets)."""
        entry = self._manifest.setdefault(
            str(key), {"source": key.source, "symbol": key.symbol, "partitions": {}}
        )
        entry[field] = value
        self._save_manifest()

    def info(self, key: DatasetKey) -> dict[str, Any]:
        return dict(self._manifest.get(str(key), {}))

    # ---------------------------------------------------------------- read

    def read(
        self, key: DatasetKey, start: datetime | None = None, end: datetime | None = None
    ) -> pd.DataFrame:
        """Bars with start <= ts_open < end."""
        years = self.years(key)
        if start is not None:
            years = [y for y in years if y >= start.astimezone(UTC).year]
        if end is not None:
            years = [y for y in years if y <= end.astimezone(UTC).year]
        if not years:
            return empty_frame()
        df = normalize(pd.concat([pd.read_parquet(self._file(key, y)) for y in years], ignore_index=True))
        mask = pd.Series(True, index=df.index)
        if start is not None:
            mask &= df["ts_open"] >= pd.Timestamp(start)
        if end is not None:
            mask &= df["ts_open"] < pd.Timestamp(end)
        return df[mask].reset_index(drop=True)

    def coverage(self, key: DatasetKey) -> tuple[datetime, datetime] | None:
        """(first ts_open, last ts_close) stored, from the manifest (no file reads)."""
        parts = self._manifest.get(str(key), {}).get("partitions", {})
        if not parts:
            return None
        first = min(datetime.fromisoformat(p["first"]) for p in parts.values())
        last = max(datetime.fromisoformat(p["last"]) for p in parts.values())
        return first, last + key.timeframe.delta

    def verify(self, key: DatasetKey) -> list[str]:
        """Partitions whose file no longer matches the recorded SHA-256 (changed or corrupted)."""
        bad = []
        for year, p in self._manifest.get(str(key), {}).get("partitions", {}).items():
            path = self._file(key, int(year))
            if not path.exists() or hashlib.sha256(path.read_bytes()).hexdigest() != p["sha256"]:
                bad.append(year)
        return bad

    def sql(self, query: str) -> pd.DataFrame:
        """Run DuckDB SQL. ``bars('source','symbol','H1')`` expands to that dataset's Parquet files."""
        import duckdb

        def expand(m: re.Match[str]) -> str:
            src, sym, tf = (s.strip().strip("'\"") for s in m.group(1).split(","))
            pattern = (self._dir(DatasetKey(src, sym, Timeframe(tf))) / "*.parquet").as_posix()
            return f"read_parquet('{pattern}')"

        with duckdb.connect() as con:
            return con.execute(re.sub(r"bars\(([^)]*)\)", expand, query)).df()


def _changed_rows(old: pd.DataFrame, merged: pd.DataFrame) -> int:
    if old.empty:
        return 0
    cols = ["ts_open", "open", "high", "low", "close"]
    joined = old[cols].merge(merged[cols], on="ts_open", suffixes=("_a", "_b"))
    diff = pd.Series(False, index=joined.index)
    for c in cols[1:]:
        diff |= joined[f"{c}_a"] != joined[f"{c}_b"]
    return int(diff.sum())
