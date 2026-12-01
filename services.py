from __future__ import annotations

import asyncio
import html
import logging
import re
import time
from typing import Optional

from aiogram import Bot
from aiogram.enums import ChatMemberStatus
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramRetryAfter
from aiogram.types import (FSInputFile, InputMediaAnimation, InputMediaAudio, InputMediaDocument, InputMediaPhoto,
                           InputMediaVideo)

import keyboards as K
from branding import BRAND, THUMB, clean_caption, demo_caption, with_brand
from config import config
from db import Database

log = logging.getLogger(__name__)

SEND_METHODS = {
    "audio": "send_audio",
    "document": "send_document",
    "video": "send_video",
    "photo": "send_photo",
    "voice": "send_voice",
    "animation": "send_animation",
}


def extract_file(message) -> Optional[tuple[str, str]]:
    """Return (file_id, file_type) from a message, or None."""
    if message.audio:
        return message.audio.file_id, "audio"
    if message.document:
        return message.document.file_id, "document"
    if message.video:
        return message.video.file_id, "video"
    if message.photo:
        return message.photo[-1].file_id, "photo"
    if message.voice:
        return message.voice.file_id, "voice"
    if message.animation:
        return message.animation.file_id, "animation"
    return None


CAPTION_LIMIT = 1024
_TAG_RE = re.compile(r"<[^>]+>")


def _u16(s: str) -> int:
    return len(s.encode("utf-16-le")) // 2


def html_visible_len(s: str) -> int:
    """Length Telegram counts for an HTML caption: visible text (no tags), in UTF-16 units."""
    return _u16(html.unescape(_TAG_RE.sub("", s or "")))


_TOKEN_RE = re.compile(r"<[^>]+>|&#?\w+;|[^<&]+|[<&]", re.S)
_VOID = {"br"}


def fit_caption(s: str, limit: int = CAPTION_LIMIT) -> str:
    """If the visible text exceeds `limit`, truncate it while KEEPING formatting:
    tags are never cut, entities (&amp;) are atomic, still-open tags are closed."""
    if html_visible_len(s) <= limit:
        return s
    budget = limit - 1  # room for "…"
    out: list[str] = []
    stack: list[str] = []
    for tok in _TOKEN_RE.findall(s):
        if tok.startswith("<") and tok.endswith(">") and len(tok) > 2:
            name = re.match(r"</?\s*([\w-]+)", tok)
            name = name.group(1).lower() if name else ""
            if tok.startswith("</"):
                if name in stack:
                    while stack:
                        t = stack.pop()
                        out.append(f"</{t}>")
                        if t == name:
                            break
            elif name not in _VOID and not tok.endswith("/>"):
                out.append(tok)
                stack.append(name)
            continue
        vis = html.unescape(tok) if tok.startswith("&") else tok
        n = _u16(vis)
        if n <= budget:
            out.append(tok)
            budget -= n
            continue
        if not tok.startswith("&"):  # cut plain text by UTF-16 budget
            cut = ""
            for ch in tok:
                if _u16(cut + ch) > budget:
                    break
                cut += ch
            out.append(cut)
        break
    out.append("…")
    # tags opened but holding no text (e.g. a custom emoji / link cut off) -> drop them cleanly
    while stack:
        out.append(f"</{stack.pop()}>")
    res = "".join(out)
    prev = None
    while prev != res:
        prev, res = res, re.sub(r"<([\w-]+)(?:\s[^>]*)?></\1>", "", res)
    return res


def build_caption(title: str, caption: str) -> str:
    """Caption exactly as the admin set it (Telegram-HTML): no title, no @id, nothing stripped.
    `title` is kept in the signature for callers but is not used."""
    return fit_caption((caption or "").strip(), CAPTION_LIMIT)


async def preview_caption(db: Database, f) -> str:
    """Branded demo caption: 𓆜… + (demo text or title) + @id, fitted to 1024 chars."""
    keys = f.keys()
    own = (f["preview_caption"] or "").strip() if "preview_caption" in keys else ""
    if not own:  # no demo text: use the song's own caption exactly; never add anything
        own = (f["caption"] or "").strip() if "caption" in keys else ""
    return fit_caption(own, CAPTION_LIMIT)


def song_link(bot_username: str, code: str) -> str:
    return f"https://t.me/{bot_username}?start={code}"


async def send_stored_file(bot: Bot, db: Database, chat_id: int, f, count_download: bool = True):
    """Full song inside the bot: re-sent by Telegram file_id (no re-upload), with 👍/👎 under it."""
    ui = await db.ui()
    likes, dislikes = await db.vote_counts(f["id"])
    method = getattr(bot, SEND_METHODS.get(f["file_type"], "send_document"))
    kw = {}
    if f["file_type"] in ("audio", "document", "video") and THUMB.exists():
        kw["thumbnail"] = FSInputFile(THUMB)  # file_id re-sends usually keep the stored thumbnail anyway
    msg = await method(chat_id, f["file_id"], caption=build_caption(f["title"], f["caption"]) or None,
                       reply_markup=K.vote_kb(f["id"], likes, dislikes, ui), **kw)
    if count_download:
        await db.inc_download(f["id"])
    return msg


# ---------------- forced join ----------------
MEMBER_TTL = 60.0       # positive membership cached 60s
NEGATIVE_TTL = 5.0      # "not joined" cached 5s (so «✅ عضو شدم» works almost immediately)
_member_cache: dict[tuple[int, int], tuple[float, bool]] = {}
_broken_notified: dict[int, float] = {}
JOINED = {ChatMemberStatus.MEMBER, ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.CREATOR}


def clear_member_cache(user_id: int | None = None) -> None:
    if user_id is None:
        _member_cache.clear()
    else:
        for k in [k for k in _member_cache if k[1] == user_id]:
            _member_cache.pop(k, None)


async def _notify_broken(bot: Bot, chat: dict, err: Exception) -> None:
    """Log + tell admins (at most once per 6h per channel) that a forced-join channel can't be checked."""
    now = time.monotonic()
    if now - _broken_notified.get(chat["chat_id"], -1e9) < 6 * 3600:
        return
    _broken_notified[chat["chat_id"]] = now
    log.warning("forced-join check impossible for %s: %s", chat["chat_id"], err)
    text = (f"⚠️ بررسی عضویت در کانال «{html.escape(str(chat['title']))}» "
            f"(<code>{chat['chat_id']}</code>) ممکن نیست؛ احتمالاً ربات ادمین کانال نیست یا کانال حذف شده.\n"
            "تا رفع مشکل، این کانال برای کاربران نادیده گرفته می‌شود.\n"
            f"<code>{html.escape(str(err))[:200]}</code>")
    for aid in config.admin_ids:
        try:
            await bot.send_message(aid, text)
        except TelegramAPIError:
            pass


async def _is_member(bot: Bot, chat: dict, user_id: int, use_cache: bool = True) -> Optional[bool]:
    """True/False, or None if the check is impossible (bot not admin, channel gone)."""
    key = (chat["chat_id"], user_id)
    hit = _member_cache.get(key)
    if use_cache and hit and hit[0] > time.monotonic():
        return hit[1]
    for _ in range(2):
        try:
            m = await bot.get_chat_member(chat["chat_id"], user_id)
            ok = m.status in JOINED or (m.status == ChatMemberStatus.RESTRICTED and getattr(m, "is_member", False))
            if len(_member_cache) > 200_000:
                _member_cache.clear()
            _member_cache[key] = (time.monotonic() + (MEMBER_TTL if ok else NEGATIVE_TTL), ok)
            return ok
        except TelegramRetryAfter as e:
            await asyncio.sleep(min(e.retry_after, 3))
        except TelegramAPIError as e:
            await _notify_broken(bot, chat, e)
            return None  # fail-open: a misconfigured channel never locks everyone out
    return None


async def missing_channels(bot: Bot, db: Database, user_id: int, use_cache: bool = True) -> list:
    """Forced-join channels the user hasn't joined (all checked concurrently)."""
    chans = await db.list_channels()
    if not chans:
        return []
    res = await asyncio.gather(*(_is_member(bot, c, user_id, use_cache) for c in chans))
    return [c for c, ok in zip(chans, res) if ok is False]


# ---------------- demos & channel posts ----------------
async def send_preview(bot: Bot, chat_id, f, reply_markup=None, caption: str | None = None):
    """Send the stored demo (voice or video), always protected: no download / forward / save."""
    kw = dict(caption=caption, reply_markup=reply_markup, protect_content=True)
    if f["preview_type"] == "video":
        return await bot.send_video(chat_id, f["preview_file_id"], supports_streaming=True, **kw)
    if f["preview_type"] == "audio":  # legacy demos from the old version
        return await bot.send_audio(chat_id, f["preview_file_id"], **kw)
    return await bot.send_voice(chat_id, f["preview_file_id"], **kw)


_INPUT_MEDIA = {
    "audio": InputMediaAudio, "document": InputMediaDocument, "video": InputMediaVideo,
    "photo": InputMediaPhoto, "animation": InputMediaAnimation,
}


async def refresh_channel_posts(bot: Bot, db: Database, fid: int, media: bool = False,
                                preview_media: bool = False) -> tuple[int, int]:
    """Re-apply the CURRENT caption (and optionally media) to every channel post of a file,
    so edits replace the old text in the channel too. Returns (updated, failed)."""
    f = await db.get_file(fid)
    if not f:
        return 0, 0
    ui = await db.ui()
    me = await bot.me()
    markup = K.channel_kb(song_link(me.username, f["code"]), ui)
    ok = bad = 0
    for p in await db.channel_posts(fid):
        is_preview = p["kind"] == "preview"
        caption = (await preview_caption(db, f)) if is_preview else (build_caption(f["title"], f["caption"]) or None)
        swap = (media and not is_preview) or (preview_media and is_preview)
        try:
            ftype = f["preview_type"] if is_preview else f["file_type"]
            if swap and ftype in _INPUT_MEDIA:
                await bot.edit_message_media(
                    chat_id=p["chat_id"], message_id=p["message_id"], reply_markup=markup,
                    media=_INPUT_MEDIA[ftype](media=f["preview_file_id"] if is_preview else f["file_id"],
                                              caption=caption, parse_mode="HTML"))
            else:  # voice media can't be swapped by editMessageMedia -> caption only
                await bot.edit_message_caption(chat_id=p["chat_id"], message_id=p["message_id"],
                                               caption=caption, reply_markup=markup)
                if swap:
                    bad += 1
                    continue
            ok += 1
        except TelegramRetryAfter as e:
            await asyncio.sleep(e.retry_after)
            bad += 1
        except TelegramBadRequest as e:
            msg = str(e).lower()
            if "not modified" in msg:
                ok += 1
            elif "not found" in msg or "message to edit" in msg:
                await db.delete_channel_post(p["chat_id"], p["message_id"])
            else:
                log.warning("channel post %s/%s not updated: %s", p["chat_id"], p["message_id"], e)
                bad += 1
        except TelegramAPIError as e:
            log.warning("channel post %s/%s not updated: %s", p["chat_id"], p["message_id"], e)
            bad += 1
        await asyncio.sleep(0.05)
    return ok, bad
