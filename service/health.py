"""Tiny health-check HTTP server for the persistent service."""

import time
from typing import Any

from aiohttp import web


class HealthServer:
    def __init__(self, port: int) -> None:
        self.port = port
        self.started_at = time.time()
        self.last_event_ts = self.started_at
        self.session_ok = False
        self._runner: Any = None

    def mark_event(self) -> None:
        self.last_event_ts = time.time()

    def set_session_ok(self, value: bool) -> None:
        self.session_ok = bool(value)

    async def start(self) -> None:
        app = web.Application()

        async def health(_request: web.Request) -> web.Response:
            return web.json_response(
                {
                    "status": "ok",
                    "uptime_s": int(time.time() - self.started_at),
                    "last_event_ts": self.last_event_ts,
                    "session_ok": self.session_ok,
                }
            )

        app.router.add_get("/health", health)
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "0.0.0.0", self.port)
        await site.start()

    async def stop(self) -> None:
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None
