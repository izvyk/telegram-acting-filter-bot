"""The Mini App's server side: reads and saves a person's answers.

    phone -> Cloudflare: the page and a check of Telegram's signature
      (worker/) -> cloudflared -> this, on a unix socket

A unix socket, so the unit's IP filter needs no hole and nothing listens on
a port. Everything the Worker checks is checked here again: it only keeps
the noise out. Who someone is comes from the signed data alone.
"""

import hashlib
import hmac
import json
import logging
import os
import time
from urllib.parse import parse_qsl

from aiohttp import web

log = logging.getLogger("casting_filter.web")

MAX_AGE = 86400  # s; signed data older than this no longer opens a profile
MAX_BODY = 64 * 1024


def signed_uid(init_data: str, bot_token: str, now: float) -> int | None:
    """The user Telegram opened the Mini App for; None if the data isn't
    signed for this bot or is too old.
    https://core.telegram.org/bots/webapps#validating-data-received-via-the-mini-app"""
    try:
        pairs = parse_qsl(init_data, keep_blank_values=True, strict_parsing=True)
        fields = dict(pairs)
        if len(fields) != len(pairs):
            return None
        given = fields.pop("hash")
        check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
        secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
        if not hmac.compare_digest(hmac.new(secret, check.encode(), hashlib.sha256).hexdigest().encode(),
                                   given.encode()):
            return None
        if not -300 <= now - int(fields["auth_date"]) <= MAX_AGE:
            return None
        return int(json.loads(fields["user"])["id"])
    except (ValueError, KeyError, TypeError):
        return None


class Web:
    def __init__(self, app, path: str):
        self.app = app  # the App (app.py)
        self.path = path
        self.runner: web.AppRunner | None = None
        self.refused: dict[int, float] = {}  # who isn't invited -> when it was logged

    async def start(self) -> None:
        server = web.Application(client_max_size=MAX_BODY)
        server.router.add_get("/api/profile", self.read)
        server.router.add_patch("/api/profile", self.change)
        # No access log: nothing in it that the bot's own lines don't say.
        self.runner = web.AppRunner(server, access_log=None)
        await self.runner.setup()
        await web.UnixSite(self.runner, self.path).start()
        # cloudflared runs as a user of its own. Any local user may connect:
        # without Telegram's signature that gets them nothing.
        os.chmod(self.path, 0o666)
        log.info("Mini App: listening on %s", self.path)

    async def stop(self) -> None:
        if self.runner is not None:
            await self.runner.cleanup()

    def _uid(self, request: web.Request) -> int:
        kind, _, data = request.headers.get("Authorization", "").partition(" ")
        uid = signed_uid(data, self.app.cfg.bot_token, time.time()) if kind == "tma" else None
        if uid is None:
            raise web.HTTPUnauthorized()
        if not self.app.has_access(uid):
            now = time.time()
            if now - self.refused.get(uid, 0) > 3600:  # not a line per request
                if len(self.refused) > 1000:
                    self.refused.clear()
                self.refused[uid] = now
                log.info("Mini App: opened by %s, who is neither the owner nor invited", uid)
            raise web.HTTPForbidden()
        return uid

    async def read(self, request: web.Request) -> web.Response:
        return self._answer(self._uid(request))

    async def change(self, request: web.Request) -> web.Response:
        uid = self._uid(request)
        try:
            change = await request.json()
        except ValueError:
            raise web.HTTPBadRequest()
        if not isinstance(change, dict):
            raise web.HTTPBadRequest()
        return self._answer(uid, self.app.change_answers(uid, change))

    def _answer(self, uid: int, bad: list[str] = ()) -> web.Response:
        return web.json_response(self.app.profile_state(uid) | {"bad": list(bad)},
                                 headers={"Cache-Control": "no-store"})
