"""All user-facing texts with defaults. Every key here is editable by the admin
from inside the bot (پنل ← ویرایش متن‌ها); overrides are stored in the settings
table as `text:<key>`."""

DEFAULT_GREETING = (
    "به ربات DARK.MUSIC78 خوش اومدین🎵\n\n"
    "🔥برای دانلود بیشتر ریمیکس ها\n"
    "به کانال ما مراجعه کنید ⬇️\n\n"
    "@DARK_MUSIC78"
)

# key -> (admin label, default value)
TEXTS: dict[str, tuple[str, str]] = {
    "greeting": ("پیام خوش‌آمد /start", DEFAULT_GREETING),
    "btn_channel": ("دکمه کانال در خوش‌آمد", "📢 ورود به کانال"),
    "menu_prompt": ("پیام نمایش منو", "👇 از منوی زیر انتخاب کنید:"),
    "join_required": ("پیام جوین اجباری",
                      "🔒 برای دریافت آهنگ ابتدا در کانال‌های زیر عضو شوید، سپس روی «✅ عضو شدم» بزنید:"),
    "btn_join_prefix": ("پیشوند دکمه کانال جوین", "📢 "),
    "btn_joined": ("دکمه «عضو شدم»", "✅ عضو شدم"),
    "not_joined": ("هشدار عضو نشدن", "❗️ هنوز در همه کانال‌ها عضو نشده‌اید."),
    "joined_ok": ("تأیید عضویت", "✅ عضویت شما تأیید شد."),
    "file_not_found": ("فایل پیدا نشد", "❌ این فایل پیدا نشد یا حذف شده است."),
    "banned": ("پیام کاربر بن‌شده", "⛔️ شما از استفاده از ربات محروم شده‌اید."),
    "vote_saved": ("ثبت رأی", "✅ رأی شما ثبت شد"),
    "vote_removed": ("حذف رأی", "رأی شما برداشته شد"),
    "btn_like": ("دکمه لایک (N = تعداد)", "👍 {n}"),
    "btn_dislike": ("دکمه دیسلایک (N = تعداد)", "👎 {n}"),
    "btn_full": ("دکمه «دریافت آهنگ» زیر پست‌های کانال", "📥 دریافت آهنگ"),
    "btn_admin_panel": ("دکمه پنل مدیریت (فقط ادمین)", "⚙️ پنل مدیریت"),
}

CANCEL = "❌ لغو"
CANCELLED = "لغو شد."
BACK = "🔙 بازگشت"

STYLE_NAMES = {
    "success": "🟢 سبز",
    "primary": "🔵 آبی",
    "danger": "🔴 قرمز",
    "none": "⚪️ بی‌رنگ (پیش‌فرض تلگرام)",
}
