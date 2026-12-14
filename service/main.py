"""Entrypoint for the persistent Telethon userbot (Option B).

Run with: ``python service/main.py`` directly, or via a panel that starts a single
root ``main.py`` (the repo also provides a root ``main.py`` shim for that case).
"""

import asyncio
import logging
import os
import sys
import time
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parents[1]
_SRC = _ROOT / "appwrite" / "functions" / "webhook" / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import importlib.util as _ilu
_spec = _ilu.spec_from_file_location("_telegram_copier_core_main_entry", _SRC / "main.py")
assert _spec is not None and _spec.loader is not None
core = _ilu.module_from_spec(_spec)
_spec.loader.exec_module(core)

from telethon import TelegramClient, events
from telethon.errors.rpcerrorlist import AuthKeyDuplicatedError
from telethon.sessions import StringSession

from service import config, handlers, state
from service.health import HealthServer

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    force=True,
)
logger = logging.getLogger("telegram_copier.service")

SERVICE_BUILD_VERSION = "2026-11-15-option-b-v1"


async def amain(dry_run: bool = False) -> None:
    logger.info("telegram_copier service build=%s starting (dry_run=%s)", SERVICE_BUILD_VERSION, dry_run)

    # 1. Validate configuration (raises with a clear message on failure).
    try:
        settings = core._load_settings_from_env()
    except Exception as exc:  # noqa: BLE001
        logger.error("CONFIG ERROR: %s: %s", type(exc).__name__, exc)
        logger.error("Fix the environment variables listed in KERIT.md section 4 and redeploy.")
        raise
    logger.info(
        "config OK: %d sources -> destination %s (catchup_limit=%d, health_port=%d)",
        len(settings.source_channel_ids),
        settings.destination_channel_id,
        config.catchup_limit(),
        config.health_port(),
    )

    if dry_run:
        # Validate shared-core import surface.
        required = [
            "_copy_single_with_optional_sanitize",
            "_forward_with_fallback",
            "_send_media_with_restriction_fallback",
            "_sanitize_message_text",
            "_should_skip_message_text",
            "_is_gif_message",
            "_load_state",
            "_save_state",
            "_verify_destination_peer",
            "_prime_source_entities",
            "_get_source_state",
            "_set_source_state",
            "_group_message_ids",
        ]
        missing = [name for name in required if not hasattr(core, name)]
        if missing:
            logger.error("CORE IMPORT ERROR: shared core is missing: %s", ", ".join(missing))
            raise RuntimeError("shared core import incomplete")
        logger.info("shared core OK: %d helpers available", len(required))

        # Check health port is free / bindable.
        import socket
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.bind(("0.0.0.0", config.health_port()))
            logger.info("health port %d is bindable", config.health_port())
        except OSError as exc:
            logger.error("HEALTH PORT ERROR: cannot bind %d: %s", config.health_port(), exc)
            raise
        finally:
            sock.close()

        logger.info("DRY RUN PASSED - configuration and imports are valid. No Telegram connection made.")
        return
    source_ids = settings.source_channel_ids
    dest_id = settings.destination_channel_id

    health = HealthServer(config.health_port())
    await health.start()
    logger.info("health server listening on port %s", config.health_port())

    client = TelegramClient(
        StringSession(settings.session_string), settings.api_id, settings.api_hash
    )
    try:
        await client.connect()
    except AuthKeyDuplicatedError as exc:
        logger.error(
            "SESSION ERROR: AuthKeyDuplicatedError - another runtime is using the same session. "
            "Stop the other runtime or generate a new SESSION_STRING."
        )
        raise RuntimeError(
            "SESSION_STRING invalidated by Telegram (AuthKeyDuplicatedError). "
            "Generate a NEW session string and set it in the host env."
        ) from exc

    if not await client.is_user_authorized():
        logger.error(
            "SESSION ERROR: SESSION_STRING is not authorized. Regenerate it with "
            "generate_session_string.py and update the host env."
        )
        raise RuntimeError("SESSION_STRING is not authorized. Create a valid user session first.")

    health.set_session_ok(True)

    resolved, entity_errors = await core._prime_source_entities(client, source_ids)
    if entity_errors:
        logger.warning("entity resolution errors: %s", entity_errors)

    # Fail fast before listening: the account must never publish into a source
    # channel, and the shared core also locks the only writable peer for this
    # process (see `_guard_write_target`).
    try:
        destination_entity = await core._verify_destination_peer(client, dest_id, source_ids)
    except Exception as exc:  # noqa: BLE001 - config error must stop the service
        logger.error("DESTINATION ERROR: %s: %s", type(exc).__name__, exc)
        raise
    logger.info(
        "destination verified: %s (%s)",
        getattr(destination_entity, "title", None) or dest_id,
        dest_id,
    )

    st, state_id = await state.load_state(client)
    state_holder: dict[str, Any] = {"id": state_id, "state": st}
    lock = asyncio.Lock()

    # Startup catch-up: drain messages newer than the saved cursor for each source.
    catchup = config.catchup_limit()
    for source_id in source_ids:
        last_id, _recent = core._get_source_state(state_holder["state"], str(source_id))
        entity = resolved.get(source_id, source_id)
        collected: list[Any] = []
        try:
            async for msg in client.iter_messages(entity, min_id=last_id, reverse=True, limit=catchup):
                collected.append(msg)
        except Exception as exc:  # noqa: BLE001
            logger.warning("catch-up fetch failed for %s: %s", source_id, exc)
            continue
        if not collected:
            continue
        logger.info("catch-up: %s messages for source %s", len(collected), source_id)
        for is_album, ids in core._group_message_ids(collected):
            group_msgs = [m for m in collected if int(getattr(m, "id", 0) or 0) in set(ids)]
            if is_album:
                await handlers.process_album(
                    client, source_id, group_msgs, dest_id, state_holder["state"], state_holder, lock
                )
            else:
                for m in group_msgs:
                    await handlers.process_single(
                        client, source_id, m, dest_id, state_holder["state"], state_holder, lock
                    )
        health.mark_event()

    # Event registration.
    @client.on(events.NewMessage(chats=source_ids))
    async def on_new_message(event) -> None:
        # Albums are handled by the Album handler to avoid double processing.
        if getattr(event.message, "grouped_id", None) is not None:
            return
        health.mark_event()
        try:
            await handlers.process_single(
                client, event.chat_id, event.message, dest_id,
                state_holder["state"], state_holder, lock,
            )
        except Exception:  # noqa: BLE001
            logger.exception("NewMessage handler error for chat %s", event.chat_id)

    @client.on(events.Album(chats=source_ids))
    async def on_album(event) -> None:
        health.mark_event()
        try:
            await handlers.process_album(
                client, event.chat_id, list(event.messages), dest_id,
                state_holder["state"], state_holder, lock,
            )
        except Exception:  # noqa: BLE001
            logger.exception("Album handler error for chat %s", event.chat_id)

    logger.info(
        "service ready: %d sources -> %s", len(source_ids), dest_id
    )

    # Reconnect loop.
    while True:
        try:
            await client.run_until_disconnected()
        except Exception as exc:  # noqa: BLE001
            logger.exception("client disconnected: %s", exc)
        health.set_session_ok(False)
        await asyncio.sleep(5)
        try:
            await client.connect()
            if await client.is_user_authorized():
                health.set_session_ok(True)
                logger.info("reconnected to Telegram")
        except Exception as exc:  # noqa: BLE001
            logger.warning("reconnect failed: %s", exc)
            await asyncio.sleep(10)


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="Telegram copier persistent service (Option B)")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate configuration and imports without connecting to Telegram.",
    )
    args = parser.parse_args()

    try:
        asyncio.run(amain(dry_run=args.dry_run))
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        logger.exception("FATAL ERROR: %s: %s", type(exc).__name__, exc)
        logger.error(
            "Service stopped. Review the error above; common causes are missing "
            "env vars, invalid SESSION_STRING, or Appwrite auth. See KERIT.md section 9."
        )
        raise


if __name__ == "__main__":
    main()
