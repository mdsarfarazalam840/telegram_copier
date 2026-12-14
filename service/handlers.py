"""Event handlers for the persistent Telethon userbot (Option B).

Shared sanitisation / filtering / restricted-fallback logic is imported from the
Appwrite function's ``main.py`` via ``PYTHONPATH`` so it is never duplicated.
"""

import asyncio
import logging
import os
import sys
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parents[1]
_SRC = _ROOT / "appwrite" / "functions" / "webhook" / "src"

import importlib.util as _ilu
_spec = _ilu.spec_from_file_location("_telegram_copier_core_main", _SRC / "main.py")
assert _spec is not None and _spec.loader is not None
core = _ilu.module_from_spec(_spec)
_spec.loader.exec_module(core)

logger = logging.getLogger("telegram_copier.service.handlers")


async def _persist(client: Any, state: dict[str, Any], state_holder: dict[str, Any]) -> None:
    try:
        new_id, _did = await core._save_state(client, state, state_holder.get("id"))
        if new_id is not None:
            state_holder["id"] = new_id
    except Exception as exc:  # noqa: BLE001 - state save must never kill the run
        logger.warning("state save failed: %s", exc)


async def _process_single_impl(
    client: Any,
    source_id: int,
    message: Any,
    dest_id: int,
    state: dict[str, Any],
    state_holder: dict[str, Any],
) -> None:
    mid = int(getattr(message, "id", 0) or 0)
    if mid <= 0:
        return
    key = str(source_id)

    last_id, recent_ids = core._get_source_state(state, key)
    recent_set = set(recent_ids)

    # Duplicate guard (restart safety + re-delivery).
    if mid in recent_set:
        return

    # Cursor gate: anything at or below the saved cursor is already handled.
    if last_id and mid <= last_id:
        recent_ids = list(recent_ids) + [mid]
        core._set_source_state(state, key, max(last_id, mid), recent_ids)
        await _persist(client, state, state_holder)
        return

    original_text = getattr(message, "message", None)
    original_text = original_text if isinstance(original_text, str) else ""

    # Drop ad / promotional messages entirely.
    if core._should_skip_message_text(original_text.strip()):
        recent_ids = list(recent_ids) + [mid]
        core._set_source_state(state, key, max(last_id, mid), recent_ids)
        await _persist(client, state, state_holder)
        return

    # Drop GIFs when configured to block them.
    if core._is_gif_message(message):
        recent_ids = list(recent_ids) + [mid]
        core._set_source_state(state, key, max(last_id, mid), recent_ids)
        await _persist(client, state, state_holder)
        return

    # Copy (with one retry on flood wait).
    for attempt in range(2):
        try:
            _copied, _skipped, _filtered, processed = await core._copy_single_with_optional_sanitize(
                client=client,
                destination_channel_id=dest_id,
                source_id=source_id,
                message=message,
            )
            break
        except core.FloodHalt as halt:
            await asyncio.sleep(int(getattr(halt, "seconds", 0) or 0) + 1)
            if attempt == 1:
                pids = list(getattr(halt, "processed_ids", ()) or ())
                if pids:
                    recent_ids = list(recent_ids) + pids
                    core._set_source_state(state, key, max(last_id, max(pids)), recent_ids)
                    await _persist(client, state, state_holder)
                return
    else:
        return

    pids = list(processed) if processed else [mid]
    if not pids:
        pids = [mid]
    recent_ids = list(recent_ids) + pids
    core._set_source_state(state, key, max(last_id, max(pids)), recent_ids)
    await _persist(client, state, state_holder)


async def process_single(
    client: Any,
    source_id: int,
    message: Any,
    dest_id: int,
    state: dict[str, Any],
    state_holder: dict[str, Any],
    lock: asyncio.Lock,
) -> None:
    async with lock:
        await _process_single_impl(client, source_id, message, dest_id, state, state_holder)


async def process_album(
    client: Any,
    source_id: int,
    messages: list[Any],
    dest_id: int,
    state: dict[str, Any],
    state_holder: dict[str, Any],
    lock: asyncio.Lock,
) -> None:
    async with lock:
        key = str(source_id)
        ids = [int(getattr(m, "id", 0) or 0) for m in messages if int(getattr(m, "id", 0) or 0) > 0]
        if not ids:
            return

        last_id, recent_ids = core._get_source_state(state, key)
        recent_set = set(recent_ids)

        # Fully-seen album → skip.
        if all(mid in recent_set for mid in ids):
            return

        by_id = {int(getattr(m, "id", 0) or 0): m for m in messages}

        # Drop blocked members.
        blocked: set[int] = set()
        for mid in list(ids):
            m = by_id[mid]
            txt = getattr(m, "message", None)
            txt = txt if isinstance(txt, str) else ""
            if core._should_skip_message_text(txt.strip()):
                blocked.add(mid)
            elif core._is_gif_message(m):
                blocked.add(mid)

        if blocked:
            recent_ids = list(recent_ids) + sorted(blocked)
            core._set_source_state(state, key, max(last_id, max(blocked)), recent_ids)
            await _persist(client, state, state_holder)
            ids = [mid for mid in ids if mid not in blocked]
            messages = [by_id[mid] for mid in ids]
            if not ids:
                return

        # If any caption was sanitised, post members individually so the cleaned
        # text is applied; otherwise keep the album grouped.
        sanitized = any(
            core._sanitize_message_text(getattr(m, "message", None) or "") != (getattr(m, "message", None) or "")
            for m in messages
        )

        if sanitized:
            for m in messages:
                await _process_single_impl(client, source_id, m, dest_id, state, state_holder)
            return

        message_ids = list(ids)
        for attempt in range(2):
            try:
                _copied, _skipped, processed = await core._forward_with_fallback(
                    client=client,
                    destination_channel_id=dest_id,
                    source_id=source_id,
                    message_ids=message_ids,
                    as_album=True,
                )
                break
            except core.FloodHalt as halt:
                await asyncio.sleep(int(getattr(halt, "seconds", 0) or 0) + 1)
                if attempt == 1:
                    pids = list(getattr(halt, "processed_ids", ()) or ())
                    if pids:
                        recent_ids = list(recent_ids) + pids
                        core._set_source_state(state, key, max(last_id, max(pids)), recent_ids)
                        await _persist(client, state, state_holder)
                    return
        else:
            return

        pids = list(processed) if processed else list(message_ids)
        if not pids:
            pids = list(message_ids)
        recent_ids = list(recent_ids) + pids
        core._set_source_state(state, key, max(last_id, max(pids)), recent_ids)
        await _persist(client, state, state_holder)
