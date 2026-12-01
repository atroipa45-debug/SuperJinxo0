"""Keyboard builders.

Colors: Bot API 9.4 added `style` ("success" green / "primary" blue /
"danger" red) to InlineKeyboardButton and KeyboardButton. aiogram >= 3.25
exposes it as a field. Every button's color is configurable: system buttons
via per-slot settings (db.SLOTS), custom buttons via their own `style` column,
falling back to the global default.

`ui` = db.ui() snapshot: texts + ui["styles"][slot].
"""
from __future__ import annotations

from typing import Iterable, Optional

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, ReplyKeyboardMarkup

import texts as T


def _fmt(tpl: str, **kw) -> str:
    try:
        return tpl.format(**kw)
    except (KeyError, IndexError, ValueError):
        return tpl


def ib(text: str, style: Optional[str] = None, *, cb: str | None = None, url: str | None = None) -> InlineKeyboardButton:
    kw: dict = {"text": text}
    if cb is not None:
        kw["callback_data"] = cb
    if url is not None:
        kw["url"] = url
    if style and style != "none":
        kw["style"] = style
    return InlineKeyboardButton(**kw)


def kb(text: str, style: Optional[str] = None) -> KeyboardButton:
    return KeyboardButton(text=text, style=style) if style and style != "none" else KeyboardButton(text=text)


def rows(buttons: list, width: int = 2) -> list[list]:
    return [buttons[i:i + width] for i in range(0, len(buttons), width)]


def btn_style(b, ui: dict) -> Optional[str]:
    """Custom button's own color, else the menu slot color."""
    s = b["style"] if "style" in b.keys() else None
    if s and s != "default":
        return None if s == "none" else s
    return ui["styles"]["menu"]


# ---------------- user ----------------
def start_kb(channel: str, buttons: Iterable, ui: dict) -> InlineKeyboardMarkup:
    r = [[ib(ui["btn_channel"], ui["styles"]["channel"], url=f"https://t.me/{channel}")]]
    for b in buttons:
        if b["kind"] == "url":
            r.append([ib(b["text"], btn_style(b, ui), url=b["response"])])
    return InlineKeyboardMarkup(inline_keyboard=r)


def main_menu(buttons: Iterable, ui: dict, is_admin: bool = False) -> Optional[ReplyKeyboardMarkup]:
    items = [kb(b["text"], btn_style(b, ui)) for b in buttons if b["kind"] != "url"]
    if is_admin:
        items.append(kb(ui["btn_admin_panel"], ui["styles"]["admin"]))
    if not items:
        return None
    return ReplyKeyboardMarkup(keyboard=rows(items, 2), resize_keyboard=True)


def vote_kb(fid: int, likes: int, dislikes: int, ui: dict) -> InlineKeyboardMarkup:
    """👍/👎 under the full song — only inside the bot (private chat)."""
    st = ui["styles"]
    return InlineKeyboardMarkup(inline_keyboard=[[
        ib(_fmt(ui["btn_like"], n=likes), st["like"], cb=f"v:{fid}:1"),
        ib(_fmt(ui["btn_dislike"], n=dislikes), st["dislike"], cb=f"v:{fid}:-1")]])


def channel_kb(link: str, ui: dict) -> InlineKeyboardMarkup:
    """Channel posts (song / voice demo / video demo): only the «📥 دریافت آهنگ» deep-link button."""
    return InlineKeyboardMarkup(inline_keyboard=[[ib(ui["btn_full"], ui["styles"]["full"], url=link)]])


def join_kb(channels: Iterable, ui: dict, payload: str = "") -> InlineKeyboardMarkup:
    st = ui["styles"]
    r = [[ib(f"{ui['btn_join_prefix']}{c['title']}", st["join"], url=c["url"])] for c in channels]
    r.append([ib(ui["btn_joined"], st["joined"], cb=f"chk:{payload}")])
    return InlineKeyboardMarkup(inline_keyboard=r)


def parse_custom_buttons(text: str) -> list[list[dict]]:
    """Admin button spec. One row per line, buttons in a row separated by '|'.
    Each button: `Text - https://url` and optional color suffix ` - green|blue|red`.
    Raises ValueError on bad input."""
    colors = {"green": "success", "سبز": "success", "blue": "primary", "آبی": "primary",
              "red": "danger", "قرمز": "danger"}
    result = []
    for line in text.strip().splitlines():
        line = line.strip()
        if not line:
            continue
        row = []
        for part in line.split("|"):
            bits = [x.strip() for x in part.split(" - ")]
            style = None
            if len(bits) >= 3 and bits[-1].lower() in colors:
                style = colors[bits.pop().lower()]
            if len(bits) < 2:
                raise ValueError(part)
            u = bits[-1]
            t = " - ".join(bits[:-1]).strip()
            if not t or not u.startswith(("http://", "https://", "tg://")):
                raise ValueError(part)
            row.append({"text": t, "url": u, "style": style})
        result.append(row)
    if not result:
        raise ValueError("empty")
    return result


def markup_from_spec(spec: list[list[dict]] | None, default_style: Optional[str]) -> Optional[InlineKeyboardMarkup]:
    if not spec:
        return None
    return InlineKeyboardMarkup(inline_keyboard=[
        [ib(b["text"], b.get("style") or default_style, url=b["url"]) for b in row] for row in spec])


# ---------------- admin ----------------
def admin_menu(s: Optional[str]) -> InlineKeyboardMarkup:
    b = [
        ib("📤 آپلود آهنگ / فایل", s, cb="a:upload"),
        ib("⚡ حالت خودکار", s, cb="a:auto"),
        ib("🗂 فایل‌ها و دموها", s, cb="a:files:0"),
        ib("📣 ارسال همگانی", s, cb="a:bc"),
        ib("🔒 جوین اجباری", s, cb="a:ch"),
        ib("🔘 دکمه‌های منو", s, cb="a:btn"),
        ib("📝 ویرایش متن‌ها", s, cb="a:texts"),
        ib("🎨 رنگ دکمه‌ها", s, cb="a:style"),
        ib("📊 آمار", s, cb="a:stats"),
        ib("🚫 بن / آنبن", s, cb="a:ban"),
        ib("💾 بکاپ دیتابیس", s, cb="a:backup"),
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows(b, 2))


def back_kb(s: Optional[str], cb: str = "a:home") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[ib(T.BACK, s, cb=cb)]])


def cancel_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[ib(T.CANCEL, "danger", cb="a:cancel")]])


def files_page_kb(files: list, page: int, total: int, per_page: int, s: Optional[str]) -> InlineKeyboardMarkup:
    r = [[ib(f"{page * per_page + i + 1}. 🎵 {f['title'] or f['code']}"[:60], s, cb=f"f:view:{f['id']}")] for i, f in enumerate(files)]
    nav = []
    if page > 0:
        nav.append(ib("◀️ قبلی", s, cb=f"a:files:{page - 1}"))
    pages = max(1, (total + per_page - 1) // per_page)
    nav.append(ib(f"{page + 1}/{pages}", None, cb="noop"))
    if (page + 1) * per_page < total:
        nav.append(ib("بعدی ▶️", s, cb=f"a:files:{page + 1}"))
    r.append(nav)
    r.append([ib(T.BACK, s, cb="a:home")])
    return InlineKeyboardMarkup(inline_keyboard=r)


def file_manage_kb(fid: int, s: Optional[str], link: Optional[str] = None) -> InlineKeyboardMarkup:
    rows = []
    if link:
        rows.append([ib("🔗 باز کردن لینک", s, url=link)])
    rows += [
        [ib("👁 مشاهده فایل", s, cb=f"f:send:{fid}"), ib("📢 ارسال آهنگ به کانال", s, cb=f"f:post:{fid}")],
        [ib("📝 ویرایش کپشن", s, cb=f"f:cap:{fid}")],
        [ib("⚡ دموی خودکار ۳۰ثانیه (از همین آهنگ)", s, cb=f"f:autoprev:{fid}")],
        [ib("🎧 آپلود دمو (کلیپ ۳۰ثانیه / ویدیو)", s, cb=f"f:upprev:{fid}")],
        [ib("📝 متن دمو", s, cb=f"f:prevcap:{fid}"), ib("👁 دیدن دمو", s, cb=f"f:viewprev:{fid}")],
        [ib("📢 ارسال دمو به کانال", s, cb=f"f:postprev:{fid}")],
        [ib("🔄 جایگزینی فایل", s, cb=f"f:repl:{fid}"), ib("🗑 حذف", "danger", cb=f"f:del:{fid}")],
        [ib(T.BACK, s, cb="a:files:0")],
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def confirm_kb(yes_cb: str, no_cb: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[ib("✅ بله", "danger", cb=yes_cb), ib("❌ خیر", "primary", cb=no_cb)]])


def style_picker(prefix: str, current: Optional[str], allow_default: bool, back_cb: str) -> InlineKeyboardMarkup:
    """Generic color picker. Callback = f'{prefix}:{style}'."""
    cur = current or "none"
    r = []
    if allow_default:
        r.append([ib("↩️ پیش‌فرض" + (" ✔️" if cur == "default" else ""), None, cb=f"{prefix}:default")])
    for key, name in T.STYLE_NAMES.items():
        r.append([ib(name + (" ✔️" if key == cur else ""), key, cb=f"{prefix}:{key}")])
    r.append([ib(T.BACK, None, cb=back_cb)])
    return InlineKeyboardMarkup(inline_keyboard=r)
