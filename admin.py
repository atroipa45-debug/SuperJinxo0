from __future__ import annotations

import html
import logging
import os
import tempfile
import time

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, Filter, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import BufferedInputFile, CallbackQuery, FSInputFile, InlineKeyboardMarkup, Message

import keyboards as K
import texts as T
from broadcast import Broadcaster
from config import config
from db import SLOTS, Database
from branding import next_cover, BRAND, DEMO_TITLE, MAX_GETFILE, THUMB, VIDEO_DEMO_MAX, brand_audio, clean_caption, \
    auto_demo_voice, clip_to_voice, trim_video
from services import html_visible_len, SEND_METHODS, build_caption, clear_member_cache, extract_file, preview_caption, \
    refresh_channel_posts, send_preview, send_stored_file, song_link

MAX_UPLOAD = 50 * 1024 * 1024  # Bot API upload limit

log = logging.getLogger(__name__)
router = Router(name="admin")
PER_PAGE = 10


class IsAdmin(Filter):
    async def __call__(self, event) -> bool:
        u = getattr(event, "from_user", None)
        return bool(u and u.id in config.admin_ids)


class PanelButton(Filter):
    """Matches the (admin-editable) admin-panel reply button text."""
    async def __call__(self, message: Message, db: Database) -> bool:
        return bool(message.text) and message.text == await db.text("btn_admin_panel")


router.message.filter(IsAdmin())
router.callback_query.filter(IsAdmin())


class S(StatesGroup):
    upload_file = State()
    auto_demo_tpl = State()
    auto_song_tpl = State()
    upload_title = State()
    upload_caption = State()
    edit_caption = State()
    replace_file = State()
    upload_preview = State()
    preview_text = State()
    bc_message = State()
    bc_buttons = State()
    ch_add = State()
    btn_text = State()
    btn_value = State()
    btn_edit_text = State()
    btn_edit_value = State()
    text_edit = State()
    ban_id = State()


async def astyle(db: Database):
    return (await db.styles())["admin"]


async def show_home(target, db: Database, edit: bool = True):
    s = await astyle(db)
    text = "⚙️ <b>پنل مدیریت</b>\nیک گزینه را انتخاب کنید:"
    if edit and isinstance(target, CallbackQuery):
        try:
            await target.message.edit_text(text, reply_markup=K.admin_menu(s))
            return
        except TelegramAPIError:
            pass
    msg = target.message if isinstance(target, CallbackQuery) else target
    await msg.answer(text, reply_markup=K.admin_menu(s))


@router.message(Command("admin"))
@router.message(PanelButton())
async def cmd_admin(message: Message, state: FSMContext, db: Database):
    await state.clear()
    await show_home(message, db, edit=False)



@router.callback_query(F.data == "a:home")
async def cb_home(cb: CallbackQuery, state: FSMContext, db: Database):
    await state.clear()
    await cb.answer()
    await show_home(cb, db)


@router.callback_query(F.data == "a:cancel")
async def cb_cancel(cb: CallbackQuery, state: FSMContext, db: Database):
    await state.clear()
    await cb.answer(T.CANCELLED)
    await show_home(cb, db)


def share_link(bot_username: str, code: str) -> str:
    return song_link(bot_username, code)


def _is_audio_doc(message: Message) -> bool:
    d = message.document
    return bool(d and ((d.mime_type or "").startswith("audio/") or
                       (d.file_name or "").lower().endswith((".mp3", ".m4a", ".flac", ".ogg", ".wav", ".aac"))))


def _is_video_doc(message: Message) -> bool:
    d = message.document
    return bool(d and (d.mime_type or "").startswith("video/"))


CHANNEL_TAG = "@dark_music78"


def _tag(v, add_channel: bool):
    """Remove other channels' @ids/links (and leftover 'Tel'/'Telegram' words); put our channel id at the end."""
    import re
    v = re.sub(r"(?:https?://)?(?:t|telegram)\.me/\S+|@[A-Za-z0-9_]{3,}", "", v or "")
    v = re.sub(r"(?i)\b(?:tel|telegram|channel|join|کانال)\b\s*[:：]?", "", v)
    v = re.sub(r"[\s|\-–—:•]+$", "", re.sub(r"^[\s|\-–—:•]+", "", re.sub(r"\s{2,}", " ", v))).strip()
    if add_channel:
        v = f"{v} {CHANNEL_TAG}".strip()
    return v or None


async def _brand_song(message: Message, bot: Bot) -> tuple[str, str, str]:
    """Embed our cover into the song and re-upload it once (title/performer untouched).
    Returns (file_id, file_type, note). Songs > 20 MB can't be downloaded by bots -> kept as-is."""
    a = message.audio
    d = message.document
    src = a or d
    cover, thumb = next_cover()
    try:
        data = await brand_audio(bot, src.file_id, getattr(src, "file_name", None), src.file_size, cover)
    except Exception:
        log.exception("branding failed")
        data = None
    if not data:
        if (src.file_size or 0) > MAX_GETFILE:
            note = "⚠️ فایل بزرگ‌تر از ۲۰ مگابایت است (محدودیت دانلود ربات)؛ کاور داخل فایل قرار نگرفت."
        else:
            note = "⚠️ قرار دادن کاور ممکن نشد؛ فایل اصلی ذخیره شد."
        return (a.file_id, "audio", note) if a else (d.file_id, "document", note)
    if len(data) > MAX_UPLOAD:
        return (src.file_id, "audio" if a else "document",
                "⚠️ فایل بعد از کاورگذاری از ۵۰ مگابایت بیشتر شد؛ فایل اصلی ذخیره شد.")
    name = getattr(src, "file_name", None) or "song.mp3"
    m = await bot.send_audio(
        message.chat.id, BufferedInputFile(data, name),
        title=_tag(a.title if a else None, False), performer=_tag(a.performer if a else None, True),
        duration=a.duration if a else None,
        thumbnail=FSInputFile(thumb) if thumb.exists() else None,
        caption="🖼 کاور و برند روی آهنگ اعمال شد (این نسخه ذخیره می‌شود).", parse_mode=None)
    # from now on the song is always re-sent by this file_id (no re-upload)
    return m.audio.file_id, "audio", ""


# ======================= AUTO MODE =======================
@router.callback_query(F.data == "a:auto")
async def cb_auto(cb: CallbackQuery, state: FSMContext, db: Database):
    await cb.answer()
    on = (await db.get_setting("auto_on")) == "1"
    dt = await db.get_setting("auto_demo_tpl") or "—"
    st = await db.get_setting("auto_song_tpl") or "—"
    from aiogram.utils.keyboard import InlineKeyboardBuilder
    kb = InlineKeyboardBuilder()
    kb.button(text="✏️ تنظیم متن‌ها", callback_data="a:auto:set")
    kb.button(text=("🔴 خاموش کردن" if on else "🟢 روشن کردن"), callback_data="a:auto:toggle")
    kb.button(text="🔙 بازگشت", callback_data="a:home")
    kb.adjust(1)
    await cb.message.answer(
        f"⚡ <b>حالت خودکار</b>: {'روشن ✅' if on else 'خاموش ❌'}\n\n"
        "وقتی روشن است، هر آهنگی بفرستید بدون هیچ سؤالی: کاور می‌خورد، عنوان از خود فایل برداشته می‌شود، "
        "دموی ۳۰ ثانیه‌ای خودکار ساخته می‌شود و متن‌های زیر (فقط با عوض شدن کد) روی دمو و آهنگ می‌نشیند.\n\n"
        f"<b>متن دمو:</b>\n{dt}\n\n<b>کپشن آهنگ:</b>\n{st}", reply_markup=kb.as_markup())


@router.callback_query(F.data == "a:auto:toggle")
async def cb_auto_toggle(cb: CallbackQuery, state: FSMContext, db: Database):
    on = (await db.get_setting("auto_on")) == "1"
    if not on and not await db.get_setting("auto_demo_tpl"):
        await cb.answer("اول متن‌ها را تنظیم کنید", show_alert=True)
        return
    await db.set_setting("auto_on", "0" if on else "1")
    await cb.answer("خاموش شد" if on else "روشن شد ✅", show_alert=True)
    await cb_auto(cb, state, db)


@router.callback_query(F.data == "a:auto:set")
async def cb_auto_set(cb: CallbackQuery, state: FSMContext):
    await state.set_state(S.auto_demo_tpl)
    await cb.answer()
    await cb.message.answer(
        "📝 متن <b>دمو</b> را دقیقاً همان‌طور که می‌خواهید بفرستید (بولد، نقل‌قول، ایموجی حفظ می‌شود).\n"
        "جای عدد کد آهنگ بنویسید <code>{code}</code>\n\nمثال:\nDemo | دمو\nCode: {code}",
        reply_markup=K.cancel_kb())


@router.message(S.auto_demo_tpl, F.text)
async def st_auto_demo_tpl(message: Message, state: FSMContext, db: Database):
    await db.set_setting("auto_demo_tpl", message.html_text.strip())
    await state.set_state(S.auto_song_tpl)
    await message.answer("🎵 حالا کپشن <b>خود آهنگ</b> را بفرستید (جای کد: <code>{code}</code>).\n"
                         "برای بدون کپشن <code>-</code> بفرستید.", reply_markup=K.cancel_kb())


@router.message(S.auto_song_tpl, F.text)
async def st_auto_song_tpl(message: Message, state: FSMContext, db: Database):
    t = message.text.strip()
    await db.set_setting("auto_song_tpl", "" if t == "-" else message.html_text.strip())
    await db.set_setting("auto_on", "1")
    await state.clear()
    await message.answer("✅ ذخیره شد و حالت خودکار روشن است. از این به بعد فقط آهنگ را بفرستید.")


def _fill(tpl: str, code) -> str:
    """Put the song number in: {code} placeholder, or the number after 'Code:' / 'کد:' in the template."""
    import re
    t = tpl or ""
    if "{code}" in t.lower():
        return re.sub(r"(?i)\{code\}", str(code), t)
    return re.sub(r"(?i)((?:code|کد)(?:\s|<[^>]+>)*[:：](?:\s|<[^>]+>)*)\d+", lambda m: m.group(1) + str(code), t)


# ======================= UPLOAD =======================
@router.callback_query(F.data == "a:upload")
async def cb_upload(cb: CallbackQuery, state: FSMContext):
    await state.set_state(S.upload_file)
    await cb.answer()
    await cb.message.answer("📤 آهنگ (یا ویدیو، سند، عکس...) را ارسال کنید.\n"
                            "روی آهنگ‌ها کاور کانال و آیدی ربات خودکار قرار می‌گیرد.", reply_markup=K.cancel_kb())


@router.message(S.upload_file)
@router.message(StateFilter(None), F.chat.type == "private", F.audio | F.document | F.video | F.voice | F.animation)
async def got_file(message: Message, state: FSMContext, bot: Bot, db: Database):
    """Admin sends any file (from the menu or just directly) -> start upload flow."""
    ex = extract_file(message)
    if not ex:
        await message.answer("❗️ لطفاً یک فایل ارسال کنید.")
        return
    file_id, ftype = ex
    default_title = ""
    if message.audio:
        a = message.audio
        default_title = " - ".join(x for x in (_tag(a.performer, False), _tag(a.title, False)) if x) or (a.file_name or "")
    elif message.document:
        default_title = message.document.file_name or ""
    note = ""
    if message.audio or _is_audio_doc(message):
        wait = await message.answer("⏳ در حال قرار دادن کاور و برند روی آهنگ...")
        file_id, ftype, note = await _brand_song(message, bot)
        try:
            await wait.delete()
        except TelegramAPIError:
            pass
    if (ftype == "audio" or message.audio or _is_audio_doc(message)) and (await db.get_setting("auto_on")) == "1":
        await state.clear()
        f = await db.add_file(file_id, ftype, default_title[:200], "")
        await db.update_file(f["id"], caption=_fill(await db.get_setting("auto_song_tpl") or "", f["id"]),
                             preview_caption=_fill(await db.get_setting("auto_demo_tpl") or "", f["id"]))
        if note:
            await message.answer(note)
        f = await db.get_file(f["id"])
        await auto_demo(message, bot, db, f)
        return
    await state.set_state(S.upload_title)
    # caption html keeps all entities exactly (nothing added or stripped)
    await state.update_data(file_id=file_id, ftype=ftype, default_title=default_title,
                            default_caption=message.html_text.strip() if message.caption else "")
    hint = f"\nبرای استفاده از عنوان پیش‌فرض «{html.escape(default_title)}» علامت <code>-</code> بفرستید." if default_title else ""
    await message.answer((note + "\n\n" if note else "") + "✏️ عنوان آهنگ/فایل را بنویسید:" + hint,
                         reply_markup=K.cancel_kb())


@router.message(S.upload_title, F.text)
async def got_title(message: Message, state: FSMContext):
    data = await state.get_data()
    title = data["default_title"] if message.text.strip() == "-" else message.text.strip()
    await state.update_data(title=title[:200])
    await state.set_state(S.upload_caption)
    keep = ("\nبرای استفاده از کپشن خود فایل علامت <code>=</code> بفرستید."
            if data.get("default_caption") else "")
    await message.answer("📝 کپشن را بنویسید (دقیقاً همان‌طور که می‌فرستید، با بولد/لینک/ایموجی، نمایش داده می‌شود).\nبرای بدون کپشن <code>-</code> بفرستید." + keep,
                         reply_markup=K.cancel_kb())


@router.message(S.upload_caption, F.text)
async def got_caption(message: Message, state: FSMContext, bot: Bot, db: Database):
    data = await state.get_data()
    t = message.text.strip()
    if t == "-":
        caption = ""
    elif t == "=":
        caption = data.get("default_caption", "")
    else:
        caption = message.html_text.strip()
    f = await db.add_file(data["file_id"], data["ftype"], data["title"], caption)
    await state.clear()
    await send_file_card(message, bot, db, f["id"], new=True)


async def send_file_card(message: Message, bot: Bot, db: Database, fid: int, new: bool = False):
    f = await db.get_file(fid)
    if not f:
        await message.answer("❌ فایل پیدا نشد.")
        return
    me = await bot.me()
    link = share_link(me.username, f["code"])
    likes, dislikes = await db.vote_counts(fid)
    s = await astyle(db)
    head = "✅ فایل ذخیره شد!\n\n" if new else ""
    demo = {"voice": "ویس ✅", "video": "ویدیو ✅", "audio": "آهنگ (قدیمی) ✅"}.get(f["preview_type"] or "", "ندارد")
    text = (f"{head}🎵 <b>{html.escape(f['title'] or '-')}</b>\n"
            f"🔗 لینک اشتراک:\n<code>{link}</code>\n\n"
            f"📥 دانلود: {f['downloads']}   👍 {likes}   👎 {dislikes}\n"
            f"🎧 دمو: {demo}\n\n"
            "ℹ️ <b>دمو:</b> «🎧 آپلود دمو» را بزنید و کلیپ ۳۰ ثانیه‌ای (آهنگ/فایل صوتی) یا ویدیو را بفرستید؛ "
            "ربات آن را ویس (یا ویدیو) قفل‌شده می‌کند، با «📝 متن دمو» متن/لیریک دلخواه را بگذارید "
            "و با «📢 ارسال دمو به کانال» همراه دکمه «📥 دریافت آهنگ» منتشر کنید.")
    kb = K.file_manage_kb(fid, s, link)
    await message.answer(text, reply_markup=kb, disable_web_page_preview=True)


# ======================= FILE MANAGER =======================
@router.callback_query(F.data.startswith("a:files:"))
async def cb_files(cb: CallbackQuery, state: FSMContext, db: Database):
    await state.clear()
    page = max(0, int(cb.data.split(":")[2]))
    files, total = await db.list_files(page, PER_PAGE)
    s = await astyle(db)
    await cb.answer()
    text = f"🗂 <b>مدیریت فایل‌ها</b> ({total} فایل)" if total else "🗂 هنوز فایلی آپلود نشده."
    try:
        await cb.message.edit_text(text, reply_markup=K.files_page_kb(files, page, total, PER_PAGE, s))
    except TelegramAPIError:
        await cb.message.answer(text, reply_markup=K.files_page_kb(files, page, total, PER_PAGE, s))


async def _sync_channel(message: Message, bot: Bot, db: Database, fid: int, **kw) -> None:
    """After an edit: replace the old caption/media on already-published channel posts too."""
    if not await db.channel_posts(fid):
        return
    ok, bad = await refresh_channel_posts(bot, db, fid, **kw)
    if ok or bad:
        await message.answer(f"🔄 پست‌های کانال به‌روزرسانی شد: {ok} موفق" + (f"، {bad} ناموفق" if bad else ""))


@router.callback_query(F.data.startswith("f:"))
async def cb_file_action(cb: CallbackQuery, state: FSMContext, bot: Bot, db: Database):
    _, action, fid = cb.data.split(":")[:3]
    fid = int(fid)
    f = await db.get_file(fid)
    if not f:
        await cb.answer("فایل پیدا نشد", show_alert=True)
        return
    if action == "view":
        await cb.answer()
        await send_file_card(cb.message, bot, db, fid)
    elif action == "send":
        await cb.answer()
        await send_stored_file(bot, db, cb.from_user.id, f, count_download=False)
    elif action == "cap":
        await state.set_state(S.edit_caption)
        await state.update_data(fid=fid)
        await cb.answer()
        await cb.message.answer("📝 کپشن فعلی:\n" + (f["caption"] or "—") +
                                "\n\nکپشن جدید را بفرستید؛ کامل جایگزین قبلی می‌شود و پست‌های کانال هم ویرایش می‌شوند "
                                "(<code>-</code> برای حذف کپشن):", reply_markup=K.cancel_kb())
    elif action == "repl":
        await state.set_state(S.replace_file)
        await state.update_data(fid=fid)
        await cb.answer()
        await cb.message.answer("🔄 فایل جدید را بفرستید (لینک و آمار حفظ می‌شود):", reply_markup=K.cancel_kb())
    elif action == "del":
        await cb.answer()
        await cb.message.answer(f"🗑 فایل «{html.escape(f['title'])}» حذف شود؟",
                                reply_markup=K.confirm_kb(f"f:delok:{fid}", f"f:view:{fid}"))
    elif action == "delok":
        await db.delete_file(fid)
        await cb.answer("حذف شد ✅", show_alert=True)
        await cb.message.edit_text("🗑 فایل حذف شد.", reply_markup=K.back_kb(await astyle(db), "a:files:0"))
    elif action == "post":
        await cb.answer()
        await post_to_channel(cb, bot, db, f, preview=False)
    elif action == "autoprev":
        await cb.answer()
        await auto_demo(cb.message, bot, db, f)
    elif action == "upprev":
        await state.set_state(S.upload_preview)
        await state.update_data(fid=fid)
        await cb.answer()
        await cb.message.answer(
            "🎧 <b>آپلود دمو</b>\n\n"
            "• کلیپ ۳۰ ثانیه‌ای که خودتان از آهنگ بریده‌اید را بفرستید (آهنگ، فایل صوتی یا ویس) → "
            f"ربات خودکار آن را <b>ویس قفل‌شده</b> (غیرقابل دانلود/فوروارد) با نام «{DEMO_TITLE}» می‌کند.\n"
            f"• یا یک <b>ویدیو</b> (تا {VIDEO_DEMO_MAX} ثانیه؛ بیشتر باشد بریده می‌شود) بفرستید.\n\n"
            "اگر روی کلیپ کپشن بگذارید، همان (با حفظ فرمت) متن دمو می‌شود.", reply_markup=K.cancel_kb())
    elif action == "prevcap":
        await state.set_state(S.preview_text)
        await state.update_data(fid=fid)
        await cb.answer()
        await cb.message.answer(
            "📝 <b>متن دمو</b> (لیریک/توضیح که زیر ویس/ویدیوی دمو در کانال می‌آید)\n\n"
            "متن فعلی:\n" + ((f["preview_caption"] or "").strip() or f"(پیش‌فرض: عنوان آهنگ)") +
            f"\n\nمتن جدید را بفرستید (دقیقاً همان‌طور که می‌فرستید نمایش داده می‌شود).\n"
            "برای برگشت به پیش‌فرض <code>-</code> بفرستید.", reply_markup=K.cancel_kb())
    elif action == "viewprev":
        if not f["preview_file_id"]:
            await cb.answer("❗️ هنوز دمو آپلود نشده.", show_alert=True)
            return
        await cb.answer()
        await send_demo_preview(cb.message, bot, db, f)
    elif action == "postprev":
        if not f["preview_file_id"]:
            await cb.answer("❗️ ابتدا با «🎧 آپلود دمو» کلیپ یا ویدیو بفرستید.", show_alert=True)
            return
        await cb.answer()
        await post_to_channel(cb, bot, db, f, preview=True)


async def auto_demo(message: Message, bot: Bot, db: Database, f) -> None:
    """⚡ 30s demo cut from the stored song itself -> locked voice, saved as the file's demo."""
    if f["file_type"] not in ("audio", "document", "voice", "video"):
        await message.answer("❗️ این نوع فایل برای ساخت دموی خودکار مناسب نیست.")
        return
    wait = await message.answer("⏳ در حال ساخت دموی ۳۰ ثانیه‌ای از آهنگ...")
    try:
        tg = await bot.get_file(f["file_id"])
        size = tg.file_size
    except TelegramAPIError as e:
        size = None
        if "too big" in str(e).lower():
            size = MAX_GETFILE + 1
    data = None
    if not size or size <= MAX_GETFILE:
        try:
            data = await auto_demo_voice(bot, f["file_id"], size)
        except Exception:
            log.exception("auto demo failed")
    if not data:
        reason = ("فایل بزرگ‌تر از ۲۰ مگابایت است (محدودیت دانلود ربات)" if size and size > MAX_GETFILE
                  else "پردازش فایل ممکن نشد")
        await wait.edit_text(f"❌ ساخت دموی خودکار ناموفق بود: {reason}.\n"
                             "می‌توانید با «🎧 آپلود دمو» کلیپ را دستی بفرستید.")
        return
    m = await bot.send_voice(message.chat.id, BufferedInputFile(data, "demo.ogg"),
                             protect_content=True)
    await db.update_file(f["id"], preview_file_id=m.voice.file_id, preview_type="voice")
    try:
        await wait.delete()
    except TelegramAPIError:
        pass
    await message.answer("✅ دموی خودکار ذخیره شد. پیش‌نمایش پست کانال:")
    f = await db.get_file(f["id"])
    await send_demo_preview(message, bot, db, f)
    await _sync_channel(message, bot, db, f["id"], preview_media=True)
    await send_file_card(message, bot, db, f["id"])


async def send_demo_preview(message: Message, bot: Bot, db: Database, f) -> None:
    """Show the admin exactly what the channel will get."""
    me = await bot.me()
    ui = await db.ui()
    await send_preview(bot, message.chat.id, f, caption=await preview_caption(db, f),
                       reply_markup=K.channel_kb(share_link(me.username, f["code"]), ui))


async def post_to_channel(cb: CallbackQuery, bot: Bot, db: Database, f, preview: bool):
    target = await db.get_setting("post_channel") or f"@{config.channel_username}"
    ui = await db.ui()
    me = await bot.me()
    link = share_link(me.username, f["code"])
    markup = K.channel_kb(link, ui)  # channel: only «📥 دریافت آهنگ» (votes are inside the bot)
    try:
        if preview:
            m = await send_preview(bot, target, f, caption=await preview_caption(db, f), reply_markup=markup)
            await db.add_channel_post(f["id"], m.chat.id, m.message_id, link, kind="preview")
        else:
            method = getattr(bot, SEND_METHODS.get(f["file_type"], "send_document"))
            m = await method(target, f["file_id"], caption=build_caption(f["title"], f["caption"]) or None,
                             reply_markup=markup)
            await db.add_channel_post(f["id"], m.chat.id, m.message_id, link, kind="file")
        await cb.message.answer(f"✅ در کانال {html.escape(str(target))} منتشر شد.")
    except TelegramAPIError as e:
        await cb.message.answer(f"❌ ارسال به کانال ناموفق بود. ربات باید ادمین کانال {html.escape(str(target))} باشد.\n"
                                f"<code>{html.escape(str(e))[:300]}</code>")


@router.message(S.edit_caption, F.text)
async def st_edit_caption(message: Message, state: FSMContext, bot: Bot, db: Database):
    fid = (await state.get_data())["fid"]
    await db.update_file(fid, caption="" if message.text.strip() == "-" else message.html_text.strip())
    await state.clear()
    await message.answer("✅ کپشن جایگزین شد.")
    await _sync_channel(message, bot, db, fid)
    await send_file_card(message, bot, db, fid)


@router.message(S.replace_file)
async def st_replace(message: Message, state: FSMContext, bot: Bot, db: Database):
    ex = extract_file(message)
    if not ex:
        await message.answer("❗️ لطفاً یک فایل بفرستید.")
        return
    fid = (await state.get_data())["fid"]
    file_id, ftype = ex
    if message.audio or _is_audio_doc(message):
        file_id, ftype, note = await _brand_song(message, bot)
        if note:
            await message.answer(note)
    await db.update_file(fid, file_id=file_id, file_type=ftype)
    await state.clear()
    await message.answer("✅ فایل جایگزین شد.")
    await _sync_channel(message, bot, db, fid, media=True)
    await send_file_card(message, bot, db, fid)


@router.message(S.upload_preview)
async def st_preview(message: Message, state: FSMContext, bot: Bot, db: Database):
    """Admin's own 30s clip -> locked voice; or a video demo (trimmed to 60s if longer)."""
    fid = (await state.get_data())["fid"]
    media = message.audio or message.voice or (message.document if _is_audio_doc(message) else None)
    video = message.video or message.animation or (message.document if _is_video_doc(message) else None)
    if not media and not video:
        await message.answer("❗️ کلیپ صوتی (آهنگ/فایل/ویس) یا ویدیو بفرستید.")
        return
    wait = await message.answer("⏳ در حال آماده‌سازی دمو...")
    if media:
        data = await clip_to_voice(bot, media.file_id, media.file_size)
        if not data:
            await wait.edit_text("❌ تبدیل به ویس ممکن نشد (فایل بیشتر از ۲۰ مگابایت است یا قابل پردازش نیست).")
            return
        m = await bot.send_voice(message.chat.id, BufferedInputFile(data, "demo.ogg"),
                                 protect_content=True)
        pid, pt = m.voice.file_id, "voice"
    else:
        pid, pt = video.file_id, "video"
        if (getattr(video, "duration", 0) or 0) > VIDEO_DEMO_MAX:
            data = await trim_video(bot, video.file_id, video.file_size)
            if data:
                m = await bot.send_video(message.chat.id, BufferedInputFile(data, "demo.mp4"),
                                         supports_streaming=True, protect_content=True)
                pid = m.video.file_id
            else:
                await message.answer(f"⚠️ برش ویدیو به {VIDEO_DEMO_MAX} ثانیه ممکن نشد (احتمالاً بیشتر از ۲۰ مگابایت)؛ "
                                     "ویدیو کامل به‌عنوان دمو ذخیره شد.")
    fields = dict(preview_file_id=pid, preview_type=pt)
    if message.caption:
        fields["preview_caption"] = message.html_text.strip()
    await db.update_file(fid, **fields)
    await state.clear()
    try:
        await wait.delete()
    except TelegramAPIError:
        pass
    await message.answer("✅ دمو ذخیره شد. پیش‌نمایش پست کانال:")
    f = await db.get_file(fid)
    await send_demo_preview(message, bot, db, f)
    await _sync_channel(message, bot, db, fid, preview_media=True)
    await send_file_card(message, bot, db, fid)


@router.message(S.preview_text, F.text)
async def st_preview_text(message: Message, state: FSMContext, bot: Bot, db: Database):
    fid = (await state.get_data())["fid"]
    val = "" if message.text.strip() == "-" else message.html_text.strip()
    await db.update_file(fid, preview_caption=val)
    await state.clear()
    f = await db.get_file(fid)
    await message.answer("✅ متن دمو جایگزین شد.")
    if f["preview_file_id"]:
        await message.answer("پیش‌نمایش پست کانال:")
        await send_demo_preview(message, bot, db, f)
    await _sync_channel(message, bot, db, fid)
    await send_file_card(message, bot, db, fid)


# ======================= BROADCAST =======================
@router.callback_query(F.data == "a:bc")
async def cb_bc(cb: CallbackQuery, state: FSMContext, db: Database):
    await state.set_state(S.bc_message)
    await cb.answer()
    n = await db.count_targets()
    await cb.message.answer(f"📣 <b>ارسال همگانی</b> به {n} کاربر\n\n"
                            "پیام مورد نظر را بفرستید (متن با فرمت، عکس، ویدیو، آهنگ، فایل...).\n"
                            "دقیقاً همان‌طور که ارسال کنید کپی می‌شود.", reply_markup=K.cancel_kb())


def bc_options_kb(data: dict) -> InlineKeyboardMarkup:
    mode = data.get("mode", "copy")
    has_btn = bool(data.get("buttons"))
    return InlineKeyboardMarkup(inline_keyboard=[
        [K.ib(("✔️ " if mode == "copy" else "") + "📋 کپی (بدون نقل‌قول)", "primary", cb="bc:mode:copy"),
         K.ib(("✔️ " if mode == "forward" else "") + "↪️ فوروارد", "primary", cb="bc:mode:forward")],
        [K.ib(("✏️ ویرایش" if has_btn else "➕ افزودن") + " دکمه شیشه‌ای", None, cb="bc:btns")],
        [K.ib("👁 پیش‌نمایش", None, cb="bc:preview")],
        [K.ib("🚀 شروع ارسال", "success", cb="bc:go"), K.ib(T.CANCEL, "danger", cb="a:cancel")],
    ])


@router.message(S.bc_message)
async def st_bc_msg(message: Message, state: FSMContext):
    await state.update_data(from_chat=message.chat.id, message_id=message.message_id, mode="copy", buttons=None)
    await state.set_state(None)
    data = await state.get_data()
    await message.answer("⚙️ تنظیمات ارسال را انتخاب کنید:", reply_markup=bc_options_kb(data))


@router.callback_query(F.data.startswith("bc:mode:"))
async def cb_bc_mode(cb: CallbackQuery, state: FSMContext):
    mode = cb.data.split(":")[2]
    data = await state.get_data()
    if "message_id" not in data:
        await cb.answer("منقضی شد", show_alert=True)
        return
    if mode not in ("copy", "forward"):
        await cb.answer()
        return
    if mode == "forward" and data.get("buttons"):
        await cb.answer("در حالت فوروارد دکمه شیشه‌ای اضافه نمی‌شود.", show_alert=True)
    else:
        await cb.answer()
    await state.update_data(mode=mode)
    await cb.message.edit_reply_markup(reply_markup=bc_options_kb(await state.get_data()))


@router.callback_query(F.data == "bc:btns")
async def cb_bc_btns(cb: CallbackQuery, state: FSMContext):
    await state.set_state(S.bc_buttons)
    await cb.answer()
    await cb.message.answer(
        "🔘 دکمه‌ها را با این فرمت بفرستید (هر خط یک ردیف، با | چند دکمه در یک ردیف، رنگ اختیاری):\n\n"
        "<code>کانال ما - https://t.me/DARK_MUSIC78 - green\n"
        "سایت - https://example.com | اینستاگرام - https://instagram.com - red</code>\n\n"
        "رنگ‌ها: green / blue / red (یا سبز / آبی / قرمز). برای حذف دکمه‌ها <code>-</code> بفرستید.",
        reply_markup=K.cancel_kb())


@router.message(S.bc_buttons, F.text)
async def st_bc_btns(message: Message, state: FSMContext):
    if message.text.strip() == "-":
        spec = None
    else:
        try:
            spec = K.parse_custom_buttons(message.text)
        except ValueError as e:
            await message.answer(f"❌ فرمت اشتباه در: <code>{html.escape(str(e))}</code>\nدوباره بفرستید.")
            return
    await state.update_data(buttons=spec)
    await state.set_state(None)
    await message.answer("✅ دکمه‌ها ذخیره شد.", reply_markup=bc_options_kb(await state.get_data()))


@router.callback_query(F.data == "bc:preview")
async def cb_bc_preview(cb: CallbackQuery, state: FSMContext, bot: Bot, db: Database):
    data = await state.get_data()
    if "message_id" not in data:
        await cb.answer("منقضی شد", show_alert=True)
        return
    await cb.answer()
    if data["mode"] == "forward":
        await bot.forward_message(cb.from_user.id, data["from_chat"], data["message_id"])
    else:
        style = (await db.styles())["broadcast"]
        await bot.copy_message(cb.from_user.id, data["from_chat"], data["message_id"],
                               reply_markup=K.markup_from_spec(data.get("buttons"), style))


@router.callback_query(F.data == "bc:go")
async def cb_bc_go(cb: CallbackQuery, state: FSMContext, db: Database, broadcaster: Broadcaster):
    data = await state.get_data()
    if "message_id" not in data:
        await cb.answer("منقضی شد", show_alert=True)
        return
    spec = data.get("buttons") if data["mode"] == "copy" else None
    bid = await db.create_broadcast(cb.from_user.id, data["from_chat"], data["message_id"], data["mode"], spec)
    await state.clear()
    await cb.answer("🚀 شروع شد")
    await cb.message.edit_text(f"🚀 ارسال همگانی #{bid} شروع شد. گزارش پیشرفت به‌زودی ارسال می‌شود.")
    broadcaster.start(bid)


@router.callback_query(F.data.startswith("bc:stop:"))
async def cb_bc_stop(cb: CallbackQuery, broadcaster: Broadcaster):
    if broadcaster.cancel(int(cb.data.split(":")[2])):
        await cb.answer("در حال توقف...")
    else:
        await cb.answer("این ارسال در حال اجرا نیست.", show_alert=True)


# ======================= FORCED JOIN =======================
async def channels_view(db: Database):
    chans = await db.list_channels()
    s = await astyle(db)
    r = [[K.ib(f"❌ {c['title']}", "danger", cb=f"ch:del:{c['id']}")] for c in chans]
    r.append([K.ib("➕ افزودن کانال", "success", cb="ch:add")])
    r.append([K.ib("📢 کانال انتشار آهنگ‌ها", s, cb="ch:post")])
    r.append([K.ib(T.BACK, s, cb="a:home")])
    text = ("🔒 <b>جوین اجباری</b>\n\n" +
            ("\n".join(f"• {html.escape(c['title'])} — <code>{c['chat_id']}</code>" for c in chans) or "کانالی ثبت نشده.") +
            "\n\nبرای حذف روی کانال بزنید. ربات باید در کانال‌ها <b>ادمین</b> باشد.")
    return text, InlineKeyboardMarkup(inline_keyboard=r)


@router.callback_query(F.data == "a:ch")
async def cb_ch(cb: CallbackQuery, state: FSMContext, db: Database):
    await state.clear()
    text, kb = await channels_view(db)
    await cb.answer()
    await cb.message.edit_text(text, reply_markup=kb)


@router.callback_query(F.data.in_({"ch:add", "ch:post"}))
async def cb_ch_add(cb: CallbackQuery, state: FSMContext):
    await state.set_state(S.ch_add)
    await state.update_data(purpose=cb.data)
    await cb.answer()
    await cb.message.answer(
        "یکی از این‌ها را بفرستید:\n• یوزرنیم کانال (مثل <code>@DARK_MUSIC78</code>)\n• آیدی عددی (مثل <code>-100123...</code>)\n"
        "• یا یک پیام از کانال فوروارد کنید.\n\nبرای کانال خصوصی، بعد از آیدی با فاصله لینک دعوت را هم بنویسید.",
        reply_markup=K.cancel_kb())


@router.message(S.ch_add)
async def st_ch_add(message: Message, state: FSMContext, bot: Bot, db: Database):
    purpose = (await state.get_data()).get("purpose", "ch:add")
    invite = None
    origin = message.forward_origin
    if origin is not None and getattr(origin, "chat", None) is not None:
        ref = origin.chat.id
    elif message.text:
        parts = message.text.split()
        ref = parts[0]
        invite = parts[1] if len(parts) > 1 else None
        if ref.lstrip("-").isdigit():
            ref = int(ref)
        elif ref.startswith("https://t.me/") and "+" not in ref:
            ref = "@" + ref.rsplit("/", 1)[-1]
    else:
        await message.answer("❗️ ورودی نامعتبر.")
        return
    try:
        chat = await bot.get_chat(ref)
        me = await bot.me()
        member = await bot.get_chat_member(chat.id, me.id)
    except TelegramAPIError as e:
        await message.answer(f"❌ کانال پیدا نشد یا ربات عضو آن نیست.\n<code>{html.escape(str(e))[:200]}</code>")
        return
    if member.status not in ("administrator", "creator"):
        await message.answer("❌ ربات در این کانال ادمین نیست. ابتدا ربات را ادمین کنید.")
        return
    if purpose == "ch:post":
        await db.set_setting("post_channel", str(chat.id))
        await state.clear()
        await message.answer(f"✅ کانال انتشار: {html.escape(chat.title or '')}")
        return
    url = invite or (f"https://t.me/{chat.username}" if chat.username else chat.invite_link)
    if not url:
        try:
            url = (await bot.create_chat_invite_link(chat.id, name="forced-join")).invite_link
        except TelegramAPIError:
            await message.answer("❌ لینک دعوت ساخته نشد؛ لینک را بعد از آیدی بنویسید.")
            return
    await db.add_channel(chat.id, chat.title or str(chat.id), url)
    # if the bot was previously unable to check this channel, allow a new warning
    from services import _broken_notified
    _broken_notified.pop(chat.id, None)
    clear_member_cache()
    await state.clear()
    text, kb = await channels_view(db)
    await message.answer("✅ اضافه شد.\n\n" + text, reply_markup=kb)


@router.callback_query(F.data.startswith("ch:del:"))
async def cb_ch_del(cb: CallbackQuery, db: Database):
    await db.delete_channel(int(cb.data.split(":")[2]))
    clear_member_cache()
    await cb.answer("حذف شد")
    text, kb = await channels_view(db)
    await cb.message.edit_text(text, reply_markup=kb)


# ======================= CUSTOM BUTTONS =======================
async def buttons_view(db: Database):
    btns = await db.list_buttons()
    s = await astyle(db)
    r = []
    for b in btns:
        icon = "🔗" if b["kind"] == "url" else "💬"
        r.append([K.ib(f"{icon} {b['text']}", K.btn_style(b, await db.ui()), cb=f"b:view:{b['id']}"),
                  K.ib("🔼", None, cb=f"b:up:{b['id']}"), K.ib("🔽", None, cb=f"b:down:{b['id']}")])
    r.append([K.ib("➕ دکمه متنی", "success", cb="b:new:text"), K.ib("➕ دکمه لینک", "success", cb="b:new:url")])
    r.append([K.ib(T.BACK, s, cb="a:home")])
    return "🔘 <b>دکمه‌های منو</b>\n💬 = پاسخ متنی (منوی پایین)   🔗 = لینک (زیر پیام خوش‌آمد)", \
        InlineKeyboardMarkup(inline_keyboard=r)


@router.callback_query(F.data == "a:btn")
async def cb_btn(cb: CallbackQuery, state: FSMContext, db: Database):
    await state.clear()
    text, kb = await buttons_view(db)
    await cb.answer()
    await cb.message.edit_text(text, reply_markup=kb)


@router.callback_query(F.data.startswith("b:"))
async def cb_btn_action(cb: CallbackQuery, state: FSMContext, db: Database):
    parts = cb.data.split(":")
    action = parts[1]
    if action == "new":
        await state.set_state(S.btn_text)
        await state.update_data(kind=parts[2])
        await cb.answer()
        await cb.message.answer("✏️ متن روی دکمه را بفرستید:", reply_markup=K.cancel_kb())
        return
    bid = int(parts[2])
    b = await db.get_button(bid)
    if not b:
        await cb.answer("پیدا نشد", show_alert=True)
        return
    if action in ("up", "down"):
        await db.move_button(bid, -1 if action == "up" else 1)
        await cb.answer()
        text, kb = await buttons_view(db)
        await cb.message.edit_text(text, reply_markup=kb)
    elif action == "view":
        await cb.answer()
        s = await astyle(db)
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [K.ib("✏️ ویرایش متن دکمه", s, cb=f"b:etext:{bid}"), K.ib("📝 ویرایش پاسخ/لینک", s, cb=f"b:eval:{bid}")],
            [K.ib("🎨 رنگ این دکمه", s, cb=f"b:color:{bid}")],
            [K.ib("🗑 حذف", "danger", cb=f"b:del:{bid}")],
            [K.ib(T.BACK, s, cb="a:btn")]])
        val = b["response"] if b["kind"] != "message" else "(پیام کپی‌شده)"
        await cb.message.edit_text(f"🔘 <b>{html.escape(b['text'])}</b>\nنوع: {b['kind']}\nرنگ: {b['style'] or 'پیش‌فرض'}\n\n"
                                   f"{html.escape(val)[:3000]}", reply_markup=kb)
    elif action == "color":
        await cb.answer()
        await cb.message.edit_text("🎨 رنگ دکمه را انتخاب کنید:",
                                   reply_markup=K.style_picker(f"bc_style:{bid}", b["style"] or "default", True, f"b:view:{bid}"))
    elif action == "del":
        await db.delete_button(bid)
        await cb.answer("حذف شد")
        text, kb = await buttons_view(db)
        await cb.message.edit_text(text, reply_markup=kb)
    elif action == "etext":
        await state.set_state(S.btn_edit_text)
        await state.update_data(bid=bid)
        await cb.answer()
        await cb.message.answer("✏️ متن جدید دکمه:", reply_markup=K.cancel_kb())
    elif action == "eval":
        await state.set_state(S.btn_edit_value)
        await state.update_data(bid=bid, kind=b["kind"])
        await cb.answer()
        await cb.message.answer("🔗 لینک جدید:" if b["kind"] == "url" else
                                "📝 پاسخ جدید را بفرستید (متن با فرمت یا هر نوع پیام):", reply_markup=K.cancel_kb())


@router.callback_query(F.data.startswith("bc_style:"))
async def cb_btn_style(cb: CallbackQuery, db: Database):
    _, bid, style = cb.data.split(":")
    await db.update_button(int(bid), style=None if style == "default" else style)
    await cb.answer("✅ رنگ ذخیره شد")
    await cb.message.edit_reply_markup(reply_markup=K.style_picker(f"bc_style:{bid}", style, True, f"b:view:{bid}"))


@router.message(S.btn_text, F.text)
async def st_btn_text(message: Message, state: FSMContext):
    await state.update_data(text=message.text.strip()[:64])
    await state.set_state(S.btn_value)
    kind = (await state.get_data())["kind"]
    await message.answer("🔗 لینک دکمه را بفرستید (https://...):" if kind == "url" else
                         "📝 پاسخ دکمه را بفرستید (متن با فرمت، یا عکس/ویدیو/فایل — همان کپی می‌شود):",
                         reply_markup=K.cancel_kb())


async def _save_value(message: Message, kind: str) -> dict | None:
    if kind == "url":
        u = (message.text or "").strip()
        if not u.startswith(("http://", "https://", "tg://")):
            await message.answer("❌ لینک نامعتبر است.")
            return None
        return {"kind": "url", "response": u, "from_chat": None, "message_id": None}
    if message.text and not message.entities:
        return {"kind": "text", "response": message.text, "from_chat": None, "message_id": None}
    # formatted text or media -> copy the message itself (keeps entities)
    return {"kind": "message", "response": message.text or message.caption or "",
            "from_chat": message.chat.id, "message_id": message.message_id}


@router.message(S.btn_value)
async def st_btn_value(message: Message, state: FSMContext, db: Database):
    data = await state.get_data()
    v = await _save_value(message, data["kind"])
    if not v:
        return
    await db.add_button(data["text"], v["kind"], v["response"], v["from_chat"], v["message_id"])
    await state.clear()
    text, kb = await buttons_view(db)
    await message.answer("✅ دکمه ساخته شد. کاربران با /start منوی جدید را می‌بینند.\n\n" + text, reply_markup=kb)


@router.message(S.btn_edit_text, F.text)
async def st_btn_etext(message: Message, state: FSMContext, db: Database):
    await db.update_button((await state.get_data())["bid"], text=message.text.strip()[:64])
    await state.clear()
    text, kb = await buttons_view(db)
    await message.answer("✅ ویرایش شد.\n\n" + text, reply_markup=kb)


@router.message(S.btn_edit_value)
async def st_btn_eval(message: Message, state: FSMContext, db: Database):
    data = await state.get_data()
    v = await _save_value(message, "url" if data["kind"] == "url" else "text")
    if not v:
        return
    await db.update_button(data["bid"], **v)
    await state.clear()
    text, kb = await buttons_view(db)
    await message.answer("✅ ویرایش شد.\n\n" + text, reply_markup=kb)


# ======================= TEXTS =======================
@router.callback_query(F.data.in_({"a:texts", "a:greet"}))
async def cb_texts(cb: CallbackQuery, state: FSMContext, db: Database):
    await state.clear()
    s = await astyle(db)
    r = [[K.ib(label, s, cb=f"t:{key}")] for key, (label, _) in T.TEXTS.items()]
    r.append([K.ib(T.BACK, s, cb="a:home")])
    await cb.answer()
    await cb.message.edit_text("📝 <b>ویرایش متن‌ها</b>\nمتن یا دکمه مورد نظر را انتخاب کنید:",
                               reply_markup=InlineKeyboardMarkup(inline_keyboard=r))


@router.callback_query(F.data.startswith("t:"))
async def cb_text_pick(cb: CallbackQuery, state: FSMContext, db: Database):
    key = cb.data[2:]
    if key.startswith("reset:"):
        k = key[6:]
        await db.reset_text(k)
        await cb.answer("✅ به پیش‌فرض برگشت", show_alert=True)
        return
    if key not in T.TEXTS:
        await cb.answer()
        return
    cur = await db.text(key)
    await state.set_state(S.text_edit)
    await state.update_data(key=key)
    await cb.answer()
    note = "\n\n(در این متن <code>{n}</code> با تعداد جایگزین می‌شود)" if "{n}" in T.TEXTS[key][1] else ""
    note += "\n\n(<code>{title}</code> با عنوان آهنگ جایگزین می‌شود)" if "{title}" in T.TEXTS[key][1] else ""
    await cb.message.answer(f"✏️ <b>{T.TEXTS[key][0]}</b>\n\nمتن فعلی:\n<pre>{html.escape(cur)}</pre>{note}\n\n"
                            "متن جدید را بفرستید (بولد/لینک حفظ می‌شود):",
                            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                                [K.ib("↩️ بازگشت به پیش‌فرض", "primary", cb=f"t:reset:{key}")],
                                [K.ib(T.CANCEL, "danger", cb="a:cancel")]]))


@router.message(S.text_edit, F.text)
async def st_text_edit(message: Message, state: FSMContext, db: Database):
    key = (await state.get_data())["key"]
    is_button = key.startswith("btn_")
    value = message.text if is_button else message.html_text
    if not is_button and html_visible_len(value) > 4000:
        await message.answer("❌ متن خیلی طولانی است (حداکثر ۴۰۰۰ کاراکتر). کوتاه‌تر بفرستید.")
        return
    await db.set_text(key, value[:64] if is_button else value)
    await state.clear()
    await message.answer("✅ ذخیره شد.")
    await show_home(message, db, edit=False)


# ======================= COLORS =======================
@router.callback_query(F.data == "a:style")
async def cb_style(cb: CallbackQuery, state: FSMContext, db: Database):
    await state.clear()
    st = await db.styles()
    names = {**{k: v for k, v in T.STYLE_NAMES.items()}, None: "⚪️ بی‌رنگ"}
    r = [[K.ib(f"🌐 رنگ پیش‌فرض همه: {names.get(st['default'] or 'none')}", st["default"], cb="sty:default")]]
    for slot, label in SLOTS.items():
        r.append([K.ib(f"{label}", st[slot], cb=f"sty:{slot}")])
    r.append([K.ib("🔘 رنگ دکمه‌های سفارشی ← بخش دکمه‌های منو", None, cb="a:btn")])
    r.append([K.ib(T.BACK, st["admin"], cb="a:home")])
    await cb.answer()
    await cb.message.edit_text("🎨 <b>رنگ دکمه‌ها</b>\nهر دکمه با رنگ فعلی‌اش نمایش داده شده. برای تغییر روی آن بزنید.\n"
                               "(نیازمند نسخه جدید تلگرام؛ در نسخه‌های قدیمی بی‌رنگ نمایش داده می‌شود)",
                               reply_markup=InlineKeyboardMarkup(inline_keyboard=r))


@router.callback_query(F.data.startswith("sty:"))
async def cb_style_slot(cb: CallbackQuery, db: Database):
    slot = cb.data[4:]
    await cb.answer()
    if slot == "default":
        cur = await db.get_setting("button_style", "success")
        await cb.message.edit_text("🌐 رنگ پیش‌فرض همه دکمه‌ها:",
                                   reply_markup=K.style_picker("setsty:default", cur, False, "a:style"))
    else:
        cur = await db.get_setting(f"style:{slot}", "default")
        await cb.message.edit_text(f"🎨 رنگ «{SLOTS.get(slot, slot)}»:",
                                   reply_markup=K.style_picker(f"setsty:{slot}", cur, True, "a:style"))


@router.callback_query(F.data.startswith("setsty:"))
async def cb_style_set(cb: CallbackQuery, db: Database):
    _, slot, style = cb.data.split(":")
    if slot == "default":
        await db.set_style(style)
        allow = False
    else:
        await db.set_slot_style(slot, style)
        allow = True
    await cb.answer("✅ ذخیره شد")
    await cb.message.edit_reply_markup(reply_markup=K.style_picker(f"setsty:{slot}", style, allow, "a:style"))


# ======================= STATS / BAN / BACKUP =======================
@router.callback_query(F.data == "a:stats")
async def cb_stats(cb: CallbackQuery, db: Database):
    u = await db.user_stats()
    f = await db.files_stats()
    await cb.answer()
    await cb.message.edit_text(
        "📊 <b>آمار ربات</b>\n\n"
        f"👥 کل کاربران: {u['total']}\n🆕 عضو جدید امروز: {u['new_today']}\n🟢 فعال ۲۴ ساعت: {u['active_today']}\n"
        f"🚫 ربات را بلاک کرده: {u['blocked']}\n⛔️ بن‌شده: {u['banned']}\n\n"
        f"🎵 فایل‌ها: {f['files']}\n📥 دانلودها: {f['downloads']}\n👍 لایک: {f['likes']}   👎 دیسلایک: {f['dislikes']}",
        reply_markup=K.back_kb(await astyle(db)))


@router.callback_query(F.data == "a:ban")
async def cb_ban(cb: CallbackQuery, state: FSMContext):
    await state.set_state(S.ban_id)
    await cb.answer()
    await cb.message.answer("🚫 آیدی عددی کاربر را بفرستید (یا یک پیام از او فوروارد کنید).\n"
                            "برای آنبن قبل از آیدی علامت <code>-</code> بگذارید، مثل <code>-123456</code>",
                            reply_markup=K.cancel_kb())


@router.message(S.ban_id)
async def st_ban(message: Message, state: FSMContext, db: Database):
    unban = False
    origin = message.forward_origin
    if origin is not None and getattr(origin, "sender_user", None) is not None:
        uid = origin.sender_user.id
    elif origin is not None and message.text is None:
        await message.answer("❌ این کاربر فوروارد پیامش را مخفی کرده؛ آیدی عددی را بفرستید.")
        return
    else:
        t = (message.text or "").strip()
        unban = t.startswith("-")
        t = t.lstrip("-")
        if not t.isdigit():
            await message.answer("❌ آیدی نامعتبر.")
            return
        uid = int(t)
    if uid in config.admin_ids:
        await message.answer("❌ نمی‌توان ادمین را بن کرد.")
        return
    ok = await db.set_banned(uid, not unban)
    await state.clear()
    await message.answer((("✅ آنبن شد: " if unban else "⛔️ بن شد: ") + f"<code>{uid}</code>") if ok
                         else "❌ این کاربر در دیتابیس نیست.")


@router.callback_query(F.data == "a:backup")
async def cb_backup(cb: CallbackQuery, bot: Bot, db: Database):
    await cb.answer("⏳")
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, f"backup-{time.strftime('%Y%m%d-%H%M%S')}.db")
        await db.backup_to(path)
        await bot.send_document(cb.from_user.id, FSInputFile(path), caption="💾 بکاپ دیتابیس")
