from __future__ import annotations

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import CommandObject, CommandStart
from aiogram.types import CallbackQuery, Message

import keyboards as K
from config import config
from db import Database
from services import clear_member_cache, missing_channels, send_stored_file

router = Router(name="user")


async def send_greeting(bot: Bot, chat_id: int, db: Database, is_admin: bool) -> None:
    ui = await db.ui()
    btns = await db.list_buttons()
    await bot.send_message(chat_id, ui["greeting"], reply_markup=K.start_kb(config.channel_username, btns, ui))
    menu = K.main_menu(btns, ui, is_admin)
    if menu:
        await bot.send_message(chat_id, ui["menu_prompt"], reply_markup=menu)


async def gate(bot: Bot, db: Database, user_id: int, is_admin: bool, payload: str = "") -> bool:
    """Forced-join gate before ANY content (song deep link, start, custom buttons).
    If not joined, sends join buttons; «✅ عضو شدم» keeps the deep-link payload."""
    if is_admin:
        return True
    missing = await missing_channels(bot, db, user_id)
    if not missing:
        return True
    ui = await db.ui()
    await bot.send_message(user_id, ui["join_required"], reply_markup=K.join_kb(missing, ui, payload[:55]))
    return False


async def deliver(bot: Bot, db: Database, user_id: int, code: str) -> bool:
    f = await db.get_file_by_code(code)
    if not f and code.startswith("song_") and code[5:].isdigit():  # also accept ?start=song_<id>
        f = await db.get_file(int(code[5:]))
    if not f:
        await bot.send_message(user_id, await db.text("file_not_found"))
        return False
    await send_stored_file(bot, db, user_id, f)
    return True


@router.message(CommandStart(), F.chat.type == "private")
async def start(message: Message, command: CommandObject, bot: Bot, db: Database, is_admin: bool):
    code = (command.args or "").strip()
    if not await gate(bot, db, message.from_user.id, is_admin, code):
        return
    if code:
        await deliver(bot, db, message.from_user.id, code)
    else:
        await send_greeting(bot, message.chat.id, db, is_admin)


@router.callback_query(F.data.startswith("chk:"))
async def check_join(cb: CallbackQuery, bot: Bot, db: Database, is_admin: bool):
    code = cb.data[4:]
    clear_member_cache(cb.from_user.id)  # user just joined: re-check live, not from cache
    missing = [] if is_admin else await missing_channels(bot, db, cb.from_user.id, use_cache=False)
    if missing:
        ui = await db.ui()
        await cb.answer(ui["not_joined"], show_alert=True)
        try:
            await cb.message.edit_reply_markup(reply_markup=K.join_kb(missing, ui, code))
        except TelegramAPIError:
            pass
        return
    await cb.answer(await db.text("joined_ok"))
    try:
        await cb.message.delete()
    except TelegramAPIError:
        pass
    if code:
        await deliver(bot, db, cb.from_user.id, code)
    else:
        await send_greeting(bot, cb.from_user.id, db, is_admin)


@router.callback_query(F.data.startswith("v:"))
async def vote(cb: CallbackQuery, db: Database):
    """👍/👎 under the full song in the bot: one vote per user, tap again = remove, other = switch."""
    try:
        _, fid, val = cb.data.split(":")
        fid, val = int(fid), int(val)
        assert val in (1, -1)
    except (ValueError, AssertionError):
        await cb.answer()
        return
    if not await db.get_file(fid):
        await cb.answer(await db.text("file_not_found"), show_alert=True)
        return
    likes, dislikes, result = await db.vote(fid, cb.from_user.id, val)
    await cb.answer(await db.text("vote_saved" if result else "vote_removed"))  # answer first = fast UI
    if cb.message:
        try:
            await cb.message.edit_reply_markup(reply_markup=K.vote_kb(fid, likes, dislikes, await db.ui()))
        except TelegramAPIError:
            pass  # "message is not modified"


@router.callback_query(F.data == "noop")
async def noop(cb: CallbackQuery):
    await cb.answer()


@router.message(F.chat.type == "private", F.text)
async def custom_button(message: Message, bot: Bot, db: Database, is_admin: bool):
    b = await db.get_button_by_text(message.text)
    if not b:
        return
    if not await gate(bot, db, message.from_user.id, is_admin):
        return
    if b["kind"] == "message" and b["from_chat"]:
        try:
            await bot.copy_message(message.chat.id, b["from_chat"], b["message_id"])
            return
        except TelegramAPIError:
            pass
    if b["response"]:
        await message.answer(b["response"], parse_mode=None)
