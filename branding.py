"""Branding: our @id in captions, cover art embedded into songs, voice demos from the admin's own clip, video demo trim.

Limits: Bot API getFile downloads files only up to 20 MB; uploads up to 50 MB.
Bigger songs are stored as-is (no embedded cover) and the admin is told why.
"""
from __future__ import annotations

import asyncio
import html
import logging
import os
import re
import tempfile
from pathlib import Path
from typing import Optional

from aiogram import Bot

log = logging.getLogger(__name__)

BRAND = "@dark_music78Bot"
DEMO_TITLE = "𓆜𓆞𓆝𓆞𓆜𓆝𓆞𓆜"
VIDEO_DEMO_MAX = 60
MAX_GETFILE = 20 * 1024 * 1024

ASSETS = Path(__file__).resolve().parent
COVER = ASSETS / "cover.jpg"      # embedded into the audio file (ID3/MP4/FLAC picture)
THUMB = ASSETS / "thumb.jpg"      # Telegram thumbnail: JPEG, <=320x320, <200 KB
# rotating covers: songs alternate cover1, cover2, ... (with matching thumbN)
_COVERS = sorted(ASSETS.glob("cover[0-9]*.jpg"))
_cover_i = 0


def next_cover() -> tuple[Path, Path]:
    """Next (cover, thumb) pair in rotation; falls back to cover.jpg/thumb.jpg."""
    global _cover_i
    if not _COVERS:
        return COVER, THUMB
    c = _COVERS[_cover_i % len(_COVERS)]
    _cover_i += 1
    t = c.with_name(c.name.replace("cover", "thumb"))
    return c, (t if t.exists() else THUMB)

_A_RE = re.compile(r"<a\s[^>]*href=\"([^\"]*)\"[^>]*>(.*?)</a>", re.I | re.S)
_TAG_SPLIT = re.compile(r"(<[^>]+>)")
_URL_RE = re.compile(r"(?:https?://|tg://)\S+|(?<![\w@/])(?:t|telegram)\.me/\S+", re.I)
_MENTION_RE = re.compile(r"(?<![\w/])@[A-Za-z][A-Za-z0-9_]{3,31}")
_BRAND_L = BRAND.lower().lstrip("@")


def _is_foreign_link(href: str) -> bool:
    """Links to other Telegram channels/bots (t.me/x, tg://resolve?domain=x) but not to us."""
    h = html.unescape(href).lower()
    if _BRAND_L in h:
        return False
    return bool(re.search(r"(?:^|//|\.)(?:t|telegram)\.me/", h) or h.startswith("tg://resolve"))


def _clean_text(seg: str) -> str:
    seg = _URL_RE.sub(lambda m: m.group(0) if _BRAND_L in m.group(0).lower() else "", seg)
    return _MENTION_RE.sub(lambda m: m.group(0) if m.group(0).lower().lstrip("@") == _BRAND_L else "", seg)


def clean_caption(text: str) -> str:
    """Strip other channels' @ids / t.me links from a Telegram-HTML caption WITHOUT touching formatting:
    bold/italic/spoiler/etc. are kept; text_links stay unless they point to another Telegram chat
    (then only the link is removed, the visible words are kept unless they are an @id).
    Only text between tags is edited, so attributes/tags are never broken."""
    if not text:
        return ""

    def a_sub(m: re.Match) -> str:
        href, inner = m.group(1), m.group(2)
        if not _is_foreign_link(href):
            return m.group(0)
        return _clean_text(inner)

    out: list[str] = []
    for orig in text.split("\n"):
        ln = _A_RE.sub(a_sub, orig)
        ln = "".join(p if p.startswith("<") else _clean_text(p) for p in _TAG_SPLIT.split(ln))
        ln = re.sub(r"<(b|i|u|s|code|strong|em|tg-spoiler)>\s*</\1>", "", ln)
        ln = re.sub(r"[ \t|\-–—:•]+$", "", ln.rstrip())
        bare = re.sub(r"<[^>]+>", "", ln).strip(" \t|-–—:•🆔🔗👉📌")
        if orig.strip() and not bare and not re.search(r"<(?:pre|blockquote|/)", ln):
            continue  # line consisted only of foreign ids/links -> drop it entirely
        if not ln.strip() and out and not out[-1].strip():
            continue
        out.append(ln)
    return "\n".join(out).strip()


def with_brand(caption_html: str) -> str:
    c = (caption_html or "").strip()
    return f"{c}\n\n{BRAND}" if c else BRAND


def demo_caption(title: str, text_html: str = "") -> str:
    """Caption of a demo post: fixed ornament + (own demo text or bold title) + our @id."""
    own = (text_html or "").strip()
    if own:  # admin's own demo text: exactly as sent, nothing added/removed
        return own
    return "\n\n".join(p for p in (DEMO_TITLE, f"<b>{html.escape(title)}</b>" if title else "") if p)


async def download(bot: Bot, file_id: str, dest: str, size: Optional[int] = None) -> bool:
    """Download via getFile. False if the file is above the 20 MB Bot API limit."""
    if size and size > MAX_GETFILE:
        return False
    tg = await bot.get_file(file_id)
    if tg.file_size and tg.file_size > MAX_GETFILE:
        return False
    await bot.download_file(tg.file_path, destination=dest)
    return True


def embed_cover(path: str, cover: Path = COVER) -> bool:
    """Embed COVER into the audio file in place. Title/performer are NOT touched.
    Comment/URL frames (often other channels' ids) are replaced by our @id. Returns True if embedded."""
    try:
        import mutagen
        from mutagen.flac import FLAC, Picture
        from mutagen.id3 import APIC, COMM, ID3, ID3NoHeaderError
        from mutagen.mp4 import MP4, MP4Cover
    except ImportError:
        log.warning("mutagen not installed; cover not embedded")
        return False
    img = cover.read_bytes()
    try:
        f = mutagen.File(path)
        if f is None:
            return False
        if isinstance(f, MP4):
            if f.tags is None:
                f.add_tags()
            f.tags["covr"] = [MP4Cover(img, imageformat=MP4Cover.FORMAT_JPEG)]
            f.tags["\xa9cmt"] = [BRAND]
            f.save()
            return True
        if isinstance(f, FLAC):
            f.clear_pictures()
            p = Picture()
            p.type, p.mime, p.desc, p.data = 3, "image/jpeg", "Cover", img
            f.add_picture(p)
            f["COMMENT"] = BRAND
            f.save()
            return True
        # MP3 and anything else with ID3
        try:
            tags = ID3(path)
        except ID3NoHeaderError:
            tags = ID3()
        for key in list(tags.keys()):
            if key.startswith(("APIC", "COMM", "W")):  # old covers, comments, URL frames
                del tags[key]
        tags.add(APIC(encoding=3, mime="image/jpeg", type=3, desc="Cover", data=img))
        tags.add(COMM(encoding=3, lang="eng", desc="", text=BRAND))
        tags.save(path, v2_version=3)
        return True
    except Exception:
        log.exception("embedding cover failed")
        return False


FFMPEG_TIMEOUT = 180  # seconds; a hung ffmpeg must not hold a slot forever
_FFMPEG_SLOTS = asyncio.Semaphore(max(1, (os.cpu_count() or 2)))


async def _ffmpeg(*args: str) -> bool:
    async with _FFMPEG_SLOTS:
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *args,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
        try:
            _, err = await asyncio.wait_for(proc.communicate(), FFMPEG_TIMEOUT)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            log.warning("ffmpeg timed out after %ss", FFMPEG_TIMEOUT)
            return False
    if proc.returncode != 0:
        log.warning("ffmpeg failed: %s", err.decode(errors="ignore")[:300])
    return proc.returncode == 0


async def voice_demo_from_path(src: str, start: int = 0, seconds: int = VIDEO_DEMO_MAX) -> Optional[bytes]:
    """Encode (up to `seconds`) as OGG/Opus (what Telegram needs for a voice message)."""
    dst = src + ".demo.ogg"
    ok = await _ffmpeg("-ss", str(start), "-t", str(seconds), "-i", src, "-vn", "-map_metadata", "-1",
                       "-ac", "2", "-ar", "48000", "-c:a", "libopus", "-b:a", "256k", "-vbr", "off", "-compression_level", "10", "-application", "audio", dst)
    if not ok or not os.path.exists(dst) or os.path.getsize(dst) == 0:
        return None
    data = await asyncio.to_thread(Path(dst).read_bytes)
    os.remove(dst)
    return data


async def clip_to_voice(bot: Bot, file_id: str, size: Optional[int] = None,
                        max_seconds: int = VIDEO_DEMO_MAX) -> Optional[bytes]:
    """Convert the admin's own (already cut) demo clip to OGG/Opus voice. Not cut here;
    only capped at `max_seconds` as a safety net. None if > 20 MB or ffmpeg failed."""
    with tempfile.TemporaryDirectory() as d:
        src = os.path.join(d, "clip")
        if not await download(bot, file_id, src, size):
            return None
        return await voice_demo_from_path(src, 0, max_seconds)


AUTO_DEMO_SECONDS = 30


async def _probe_duration(path: str) -> Optional[float]:
    try:
        proc = await asyncio.create_subprocess_exec(
            "ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), 30)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            return None
        return float(out.decode().strip())
    except Exception:
        return None


async def auto_demo_voice(bot: Bot, file_id: str, size: Optional[int] = None,
                          duration: Optional[int] = None, seconds: int = AUTO_DEMO_SECONDS) -> Optional[bytes]:
    """Cut a `seconds` clip from the song itself (from ~1/3 in, the usual hook area) -> OGG/Opus voice.
    None if > 20 MB (getFile limit) or ffmpeg failed."""
    with tempfile.TemporaryDirectory() as d:
        src = os.path.join(d, "song")
        if not await download(bot, file_id, src, size):
            return None
        duration = duration or await _probe_duration(src)
        start = 0
        if duration and duration > seconds:
            start = max(0, min(int(duration) // 3, int(duration) - seconds))
        data = await voice_demo_from_path(src, start, seconds)
        if not data and start:
            data = await voice_demo_from_path(src, 0, seconds)
        return data


async def brand_audio(bot: Bot, file_id: str, file_name: Optional[str], size: Optional[int],
                      cover: Path = COVER) -> Optional[bytes]:
    """Download and embed our cover -> tagged bytes. None if > 20 MB or tagging failed."""
    ext = os.path.splitext(file_name or "")[1].lower() or ".mp3"
    with tempfile.TemporaryDirectory() as d:
        src = os.path.join(d, "song" + ext)
        if not await download(bot, file_id, src, size):
            return None
        # mutagen + file IO are blocking -> worker thread, event loop stays free
        if not await asyncio.to_thread(embed_cover, src, cover):
            return None
        return await asyncio.to_thread(Path(src).read_bytes)


async def trim_video(bot: Bot, file_id: str, size: Optional[int], seconds: int = VIDEO_DEMO_MAX) -> Optional[bytes]:
    """Trim a video to `seconds` (stream copy, fast). None if > 20 MB or ffmpeg failed."""
    with tempfile.TemporaryDirectory() as d:
        src, dst = os.path.join(d, "src.mp4"), os.path.join(d, "demo.mp4")
        if not await download(bot, file_id, src, size):
            return None
        if not await _ffmpeg("-i", src, "-t", str(seconds), "-c", "copy", "-movflags", "+faststart", dst):
            return None
        return await asyncio.to_thread(Path(dst).read_bytes)
