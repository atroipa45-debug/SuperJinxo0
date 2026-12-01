from __future__ import annotations

import asyncio
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.types import ErrorEvent
import logging

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage

from broadcast import Broadcaster
from config import config
from db import Database
import admin, user
from middlewares import UserMiddleware


async def main() -> None:
    logging.basicConfig(level=config.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if not config.bot_token:
        raise SystemExit("BOT_TOKEN is not set")
    if not config.admin_ids:
        logging.warning("ADMIN_IDS is empty: nobody can open the admin panel")
    db = Database(config.db_path)
    await db.connect()
    logging.info("DB: %s", config.db_path)

    bot = Bot(config.bot_token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    broadcaster = Broadcaster(bot, db, config.broadcast_rate)

    dp = Dispatcher(storage=MemoryStorage())
    mw = UserMiddleware(db=db, broadcaster=broadcaster)
    dp.message.outer_middleware(mw)
    dp.callback_query.outer_middleware(mw)
    dp.include_router(admin.router)
    dp.include_router(user.router)

    async def on_startup():
        await bot.delete_webhook(drop_pending_updates=False)
        await broadcaster.resume_all()
        me = await bot.me()
        logging.info("Started as @%s", me.username)

    @dp.errors()
    async def on_error(event: ErrorEvent):
        # never let one bad update (user blocked bot, deleted msg, query too old...) crash/spam logs
        exc = event.exception
        if isinstance(exc, (TelegramForbiddenError, TelegramBadRequest)):
            logging.info("telegram error ignored: %s", exc)
        else:
            logging.exception("unhandled error in update", exc_info=exc)
        # stop the spinner on the user's button if the handler died before answering
        cq = event.update.callback_query
        if cq is not None:
            try:
                await cq.answer()
            except Exception:
                pass  # already answered / too old
        return True

    async def on_shutdown():
        # stop broadcasts while the DB is still open, so their cursor is saved (no duplicate sends on resume)
        tasks = [t for t in broadcaster.tasks.values() if not t.done()]
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    dp.startup.register(on_startup)
    dp.shutdown.register(on_shutdown)
    try:
        # handle_as_tasks=True (default): each update processed concurrently -> non-blocking
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types(),
                               handle_signals=True, tasks_concurrency_limit=200)
    finally:
        await db.close()
        await bot.session.close()


def run() -> None:
    try:
        import uvloop  # type: ignore
        uvloop.install()
    except ImportError:
        pass
    asyncio.run(main())


if __name__ == "__main__":
    run()
