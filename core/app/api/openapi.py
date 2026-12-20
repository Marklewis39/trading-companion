"""Export the API's OpenAPI schema to ``core/openapi.json`` (input for the generated TypeScript client).

python -m app.api.openapi          write the file
python -m app.api.openapi --check  exit 1 if the file is out of date (CI drift check)
"""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

SCHEMA_FILE = Path(__file__).resolve().parents[2] / "openapi.json"


def schema() -> dict[str, Any]:
    from app.connectors.paper import PaperBroker
    from app.execution import ExecutionEngine, PermissionStore
    from app.journal import AuditLog, TradeJournal
    from app.risk import RiskLedger, RiskManager

    from .auth import Auth
    from .server import CoreServices, create_app
    from .vault import MemoryBackend, Vault

    engine = ExecutionEngine(live=None, paper=PaperBroker([]), risk=RiskManager(RiskLedger()),
                             permissions=PermissionStore("schema"), data_dir=Path(tempfile.gettempdir()))  # fmt: skip
    core = CoreServices(engine=engine, journal=TradeJournal(), audit=AuditLog(), vault=Vault(MemoryBackend()))
    guard = create_app(core, Auth(), hosts=set())
    return guard.app.openapi()  # type: ignore[attr-defined, no-any-return]


def render() -> str:
    return json.dumps(schema(), indent=1, sort_keys=True) + "\n"


def main(argv: list[str]) -> int:
    text = render()
    if "--check" in argv:
        current = SCHEMA_FILE.read_text(encoding="utf-8") if SCHEMA_FILE.exists() else ""
        if current != text:
            print("openapi.json is out of date: run  python -m app.api.openapi", file=sys.stderr)
            return 1
        return 0
    SCHEMA_FILE.write_text(text, encoding="utf-8", newline="\n")
    return 0


if __name__ == "__main__":
    asyncio.set_event_loop_policy(None)
    raise SystemExit(main(sys.argv[1:]))
