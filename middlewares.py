from __future__ import annotations

import time
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject

from config import config


class UserMiddleware(BaseMiddleware):
    """Registers users, blocks banned ones, injects db/services."""

    RATE = 0.4  # min seconds between two updates of one (non-admin) user
    SEEN_EVERY = 300  # seconds: don't write users.last_seen on every single update

    def __init__(self, **deps: Any):
        self.deps = deps
        self._seen: dict[int, float] = {}
        self._hits: dict[int, float] = {}

    async def __call__(self, handler: Callable[[TelegramObject, dict], Awaitable[Any]],
                       event: TelegramObject, data: dict[str, Any]) -> Any:
        data.update(self.deps)
        db = self.deps["db"]
        user = data.get("event_from_user")
        chat = data.get("event_chat")
        if user and chat is not None and chat.type == "private":
            now = time.monotonic()
            if now - self._seen.get(user.id, -1e9) > self.SEEN_EVERY:
                if len(self._seen) > 100_000:
                    self._seen.clear()
                self._seen[user.id] = now
                await db.upsert_user(user.id, user.username, user.first_name)
            if user.id not in config.admin_ids:
                # flood protection: drop updates from a user arriving faster than RATE
                last = self._hits.get(user.id, -1e9)
                if now - last < self.RATE:
                    if isinstance(event, CallbackQuery):
                        try:
                            await event.answer()
                        except Exception:
                            pass
                    return None
                if len(self._hits) > 100_000:
                    self._hits.clear()
                self._hits[user.id] = now
            if user.id not in config.admin_ids and await db.is_banned(user.id):
                msg = await db.text("banned")
                try:
                    if isinstance(event, Message):
                        await event.answer(msg)
                    elif isinstance(event, CallbackQuery):
                        await event.answer(msg, show_alert=True)
                except Exception:
                    pass  # banned user blocked the bot / query expired
                return None
        data["is_admin"] = bool(user and user.id in config.admin_ids)
        return await handler(event, data)
