"""Resumable, rate-limited broadcast engine.

- Paces sends to `rate` msg/s (Telegram limit ~30/s for bulk).
- On RetryAfter: sleeps the requested time and retries the same user.
- On Forbidden (bot blocked / user deactivated): marks user blocked, skips.
- Progress (cursor = last user id processed) persisted every chunk, so a
  restart resumes where it stopped (started again in on_startup).
"""
from __future__ import annotations

import asyncio
import json
import logging
import time

from aiogram import Bot
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramNetworkError,
    TelegramRetryAfter,
)

import keyboards as K
from db import Database

log = logging.getLogger(__name__)

CHUNK = 200
PROGRESS_EVERY = 10.0  # seconds


class Broadcaster:
    def __init__(self, bot: Bot, db: Database, rate: float = 25.0):
        self.bot, self.db = bot, db
        self.interval = 1.0 / max(1.0, min(rate, 30.0))
        self.tasks: dict[int, asyncio.Task] = {}
        self.cancel_flags: set[int] = set()

    def start(self, bid: int) -> None:
        if bid in self.tasks and not self.tasks[bid].done():
            return
        self.tasks[bid] = asyncio.create_task(self._run(bid))

    def cancel(self, bid: int) -> bool:
        """Returns False if that broadcast isn't running in this process."""
        t = self.tasks.get(bid)
        if not t or t.done():
            return False
        self.cancel_flags.add(bid)
        return True

    async def resume_all(self) -> None:
        for b in await self.db.running_broadcasts():
            if b["status"] in ("running", "paused"):
                log.info("resuming broadcast %s from cursor %s", b["id"], b["cursor"])
                self.start(b["id"])

    async def _send_one(self, b, uid: int, markup) -> str:
        """Returns 'ok' | 'blocked' | 'failed'."""
        for attempt in range(5):
            try:
                if b["mode"] == "forward":
                    await self.bot.forward_message(uid, b["from_chat"], b["message_id"])
                else:
                    await self.bot.copy_message(uid, b["from_chat"], b["message_id"], reply_markup=markup)
                return "ok"
            except TelegramRetryAfter as e:
                log.warning("RetryAfter %ss", e.retry_after)
                await asyncio.sleep(e.retry_after + 1)
            except TelegramForbiddenError:
                return "blocked"
            except TelegramBadRequest as e:
                msg = str(e).lower()
                if "chat not found" in msg or "user is deactivated" in msg or "peer_id_invalid" in msg:
                    return "blocked"
                return "failed"
            except TelegramNetworkError:
                await asyncio.sleep(2 ** attempt)
            except Exception:
                log.exception("broadcast send error")
                return "failed"
        return "failed"

    def _report(self, b, sent, failed, blocked, done=False) -> str:
        total = b["total"] or 1
        processed = sent + failed + blocked
        pct = min(100, processed * 100 // total)
        head = "✅ ارسال همگانی به پایان رسید" if done else "⏳ در حال ارسال همگانی..."
        return (f"{head}\n\n"
                f"👥 کل: {b['total']}\n"
                f"📨 موفق: {sent}\n"
                f"🚫 بلاک/حذف‌شده: {blocked}\n"
                f"⚠️ ناموفق: {failed}\n"
                f"📊 پیشرفت: {pct}%")

    async def _update_progress(self, b, text: str, cancel_btn: bool) -> None:
        markup = None
        if cancel_btn:
            from aiogram.types import InlineKeyboardMarkup
            markup = InlineKeyboardMarkup(inline_keyboard=[[K.ib("⛔️ توقف ارسال", "danger", cb=f"bc:stop:{b['id']}")]])
        try:
            if b["progress_msg"]:
                await self.bot.edit_message_text(text, chat_id=b["admin_id"], message_id=b["progress_msg"],
                                                 reply_markup=markup)
            else:
                m = await self.bot.send_message(b["admin_id"], text, reply_markup=markup)
                await self.db.set_broadcast_progress_msg(b["id"], m.message_id)
        except TelegramBadRequest as e:
            if "not modified" not in str(e).lower():
                log.debug("progress update failed: %s", e)
        except Exception as e:
            log.debug("progress update failed: %s", e)

    async def _run(self, bid: int) -> None:
        b = await self.db.get_broadcast(bid)
        if not b:
            return
        style = (await self.db.styles())["broadcast"]
        spec = json.loads(b["markup"]) if b["markup"] else None
        markup = K.markup_from_spec(spec, style)
        cursor, sent, failed, blocked = b["cursor"], b["sent"], b["failed"], b["blocked"]
        last_report = 0.0
        next_at = time.monotonic()
        try:
            while True:
                uids = await self.db.broadcast_targets(cursor, CHUNK)
                if not uids:
                    break
                for uid in uids:
                    if bid in self.cancel_flags:
                        raise asyncio.CancelledError
                    now = time.monotonic()
                    if now < next_at:
                        await asyncio.sleep(next_at - now)
                    next_at = max(next_at, time.monotonic()) + self.interval
                    res = await self._send_one(b, uid, markup)
                    if res == "ok":
                        sent += 1
                    elif res == "blocked":
                        blocked += 1
                        await self.db.mark_blocked(uid)
                    else:
                        failed += 1
                    cursor = uid
                    if time.monotonic() - last_report > PROGRESS_EVERY:
                        last_report = time.monotonic()
                        await self.db.save_broadcast_progress(bid, cursor, sent, failed, blocked)
                        b = await self.db.get_broadcast(bid)
                        await self._update_progress(b, self._report(b, sent, failed, blocked), True)
                await self.db.save_broadcast_progress(bid, cursor, sent, failed, blocked)
            await self.db.set_broadcast_status(bid, "done")
            b = await self.db.get_broadcast(bid)
            await self._update_progress(b, self._report(b, sent, failed, blocked, done=True), False)
        except asyncio.CancelledError:
            await self.db.save_broadcast_progress(bid, cursor, sent, failed, blocked)
            if bid in self.cancel_flags:
                self.cancel_flags.discard(bid)
                await self.db.set_broadcast_status(bid, "cancelled")
                b = await self.db.get_broadcast(bid)
                await self._update_progress(b, "⛔️ ارسال متوقف شد.\n\n" + self._report(b, sent, failed, blocked), False)
            # else: shutdown -> status stays 'running', resumes on next start
        except Exception:
            log.exception("broadcast %s crashed", bid)
            await self.db.save_broadcast_progress(bid, cursor, sent, failed, blocked)
            # don't leave it 'running' -> it would crash again on every restart
            await self.db.set_broadcast_status(bid, "failed")
            try:
                await self.bot.send_message(b["admin_id"], f"❌ ارسال همگانی #{bid} به‌دلیل خطا متوقف شد "
                                            f"({sent} ارسال موفق). جزئیات در لاگ.")
            except Exception:
                pass
