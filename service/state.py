"""State helpers for the persistent service.

Thin wrappers around the shared core's Appwrite-backed state functions so the
service package has a stable, importable surface.
"""

import sys
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parents[1]
_SRC = _ROOT / "appwrite" / "functions" / "webhook" / "src"

import importlib.util as _ilu
_spec = _ilu.spec_from_file_location("_telegram_copier_core_main_state", _SRC / "main.py")
assert _spec is not None and _spec.loader is not None
core = _ilu.module_from_spec(_spec)
_spec.loader.exec_module(core)


async def load_state(client: Any) -> tuple[dict[str, Any], Any]:
    state, state_id = await core._load_state(client)
    if not isinstance(state, dict) or "sources" not in state:
        state = {"sources": {}}
    return state, state_id


async def save_state(client: Any, state: dict[str, Any], state_id: Any) -> Any:
    new_id, _did = await core._save_state(client, state, state_id)
    return new_id if new_id is not None else state_id
