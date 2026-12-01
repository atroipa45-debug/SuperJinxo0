"""Database layer (SQLite + WAL via aiosqlite).

All SQL lives in this module and uses only portable SQL, so a PostgreSQL
backend (asyncpg) can be added by re-implementing this one class.
"""
from __future__ import annotations

import json
import os
import secrets
import string
import time
from typing import Any, Optional

import aiosqlite

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    username TEXT,
    first_name TEXT,
    joined_at INTEGER NOT NULL,
    last_seen INTEGER NOT NULL,
    banned INTEGER NOT NULL DEFAULT 0,
    blocked INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS files (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT UNIQUE NOT NULL,
    file_id TEXT NOT NULL,
    file_type TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    caption TEXT NOT NULL DEFAULT '',
    downloads INTEGER NOT NULL DEFAULT 0,
    preview_file_id TEXT,
    preview_type TEXT,
    preview_caption TEXT NOT NULL DEFAULT '',
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS votes (
    file_id INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL,
    value INTEGER NOT NULL,
    PRIMARY KEY (file_id, user_id)
);
CREATE TABLE IF NOT EXISTS channel_posts (
    file_id INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
    chat_id INTEGER NOT NULL,
    message_id INTEGER NOT NULL,
    full_url TEXT,
    kind TEXT NOT NULL DEFAULT 'file',
    PRIMARY KEY (chat_id, message_id)
);
CREATE TABLE IF NOT EXISTS channels (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id INTEGER UNIQUE NOT NULL,
    title TEXT NOT NULL,
    url TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS buttons (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    text TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'text',
    from_chat INTEGER,
    message_id INTEGER,
    response TEXT NOT NULL DEFAULT '',
    style TEXT,
    position INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS broadcasts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    admin_id INTEGER NOT NULL,
    from_chat INTEGER NOT NULL,
    message_id INTEGER NOT NULL,
    mode TEXT NOT NULL,
    markup TEXT,
    status TEXT NOT NULL DEFAULT 'running',
    cursor INTEGER NOT NULL DEFAULT 0,
    total INTEGER NOT NULL DEFAULT 0,
    sent INTEGER NOT NULL DEFAULT 0,
    failed INTEGER NOT NULL DEFAULT 0,
    blocked INTEGER NOT NULL DEFAULT 0,
    progress_msg INTEGER,
    created_at INTEGER NOT NULL,
    finished_at INTEGER
);
CREATE INDEX IF NOT EXISTS idx_users_active ON users(blocked, banned, id);
CREATE INDEX IF NOT EXISTS idx_votes_file ON votes(file_id, value);
CREATE INDEX IF NOT EXISTS idx_posts_file ON channel_posts(file_id);
"""

VALID_STYLES = ("success", "primary", "danger", "none")
# system button slots whose color admin can set individually
SLOTS = {
    "channel": "دکمه کانال (استارت)",
    "like": "👍 لایک",
    "dislike": "👎 دیسلایک",
    "join": "دکمه کانال‌های جوین",
    "joined": "✅ عضو شدم",
    "full": "📥 دریافت آهنگ (زیر پست کانال)",
    "menu": "دکمه‌های منوی اصلی (پیش‌فرض)",
    "admin": "دکمه‌های پنل مدیریت",
    "broadcast": "دکمه‌های ارسال همگانی",
}
# when unset, these slots use their own natural color instead of the global one
SLOT_DEFAULTS = {"like": "success", "dislike": "danger"}


def _now() -> int:
    return int(time.time())


def gen_code(n: int = 8) -> str:
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(n))


class Database:
    def __init__(self, path: str):
        self.path = path
        self.conn: Optional[aiosqlite.Connection] = None
        # in-memory caches (single-process bot): settings + forced-join channels
        self._settings: dict[str, str] = {}
        self._settings_loaded = False
        self._channels: Optional[list] = None

    async def connect(self) -> None:
        if self.path != ":memory:":
            os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
        self.conn = await aiosqlite.connect(self.path)
        self.conn.row_factory = aiosqlite.Row
        await self.conn.execute("PRAGMA journal_mode=WAL")
        await self.conn.execute("PRAGMA synchronous=NORMAL")
        await self.conn.execute("PRAGMA foreign_keys=ON")
        await self.conn.execute("PRAGMA busy_timeout=5000")
        await self.conn.executescript(SCHEMA)
        await self._migrate()
        await self.conn.commit()

    async def _migrate(self) -> None:
        cols = {r["name"] for r in await self._all("PRAGMA table_info(files)")}
        for col in ("preview_file_id", "preview_type"):
            if col not in cols:
                await self.conn.execute(f"ALTER TABLE files ADD COLUMN {col} TEXT")
        if "preview_caption" not in cols:
            await self.conn.execute("ALTER TABLE files ADD COLUMN preview_caption TEXT NOT NULL DEFAULT ''")
        bcols = {r["name"] for r in await self._all("PRAGMA table_info(buttons)")}
        if "style" not in bcols:
            await self.conn.execute("ALTER TABLE buttons ADD COLUMN style TEXT")
        pcols = {r["name"] for r in await self._all("PRAGMA table_info(channel_posts)")}
        if "full_url" not in pcols:
            await self.conn.execute("ALTER TABLE channel_posts ADD COLUMN full_url TEXT")
        if "kind" not in pcols:
            await self.conn.execute("ALTER TABLE channel_posts ADD COLUMN kind TEXT NOT NULL DEFAULT 'file'")
            # old versions marked demo posts by having a full_url
            await self.conn.execute("UPDATE channel_posts SET kind='preview' WHERE full_url IS NOT NULL")

    async def close(self) -> None:
        if self.conn:
            await self.conn.close()

    # ---------- helpers ----------
    async def _one(self, sql: str, args: tuple = ()) -> Optional[aiosqlite.Row]:
        async with self.conn.execute(sql, args) as cur:
            return await cur.fetchone()

    async def _all(self, sql: str, args: tuple = ()) -> list[aiosqlite.Row]:
        async with self.conn.execute(sql, args) as cur:
            return list(await cur.fetchall())

    async def _exec(self, sql: str, args: tuple = ()) -> int:
        """Run a write statement and return the number of affected rows."""
        cur = await self.conn.execute(sql, args)
        await self.conn.commit()
        return cur.rowcount

    async def _insert(self, sql: str, args: tuple = ()) -> int:
        """Run an INSERT and return the new row id.
        (sqlite's lastrowid is connection-wide, so it must never be used for UPDATE/DELETE.)"""
        cur = await self.conn.execute(sql, args)
        await self.conn.commit()
        return cur.lastrowid

    # ---------- settings ----------
    async def get_setting(self, key: str, default: str | None = None) -> str | None:
        if not self._settings_loaded:
            self._settings = {r["key"]: r["value"] for r in await self._all("SELECT key,value FROM settings")}
            self._settings_loaded = True
        return self._settings.get(key, default)

    async def set_setting(self, key: str, value: str) -> None:
        await self._exec(
            "INSERT INTO settings(key,value) VALUES(?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )
        self._settings[key] = value

    async def text(self, key: str, **fmt) -> str:
        from texts import TEXTS
        default = TEXTS[key][1]
        val = await self.get_setting(f"text:{key}", default)
        if fmt:
            try:
                return val.format(**fmt)
            except (KeyError, IndexError, ValueError):
                return default.format(**fmt)
        return val

    async def set_text(self, key: str, value: str) -> None:
        from texts import TEXTS
        if key not in TEXTS:
            raise KeyError(key)
        await self.set_setting(f"text:{key}", value)

    async def reset_text(self, key: str) -> None:
        await self._exec("DELETE FROM settings WHERE key=?", (f"text:{key}",))
        self._settings.pop(f"text:{key}", None)

    async def ui(self) -> dict:
        """Snapshot of all texts + slot styles (served from memory cache)."""
        from texts import TEXTS
        d = {k: await self.get_setting(f"text:{k}", v[1]) for k, v in TEXTS.items()}
        d["styles"] = await self.styles()
        return d

    async def get_style(self) -> Optional[str]:
        """Default button color. None = Telegram default. Default: success (green)."""
        s = await self.get_setting("button_style", "success")
        return None if s == "none" else s

    async def set_style(self, style: str) -> None:
        if style not in VALID_STYLES:
            raise ValueError(style)
        await self.set_setting("button_style", style)

    async def get_slot_style(self, slot: str) -> Optional[str]:
        """Per-button color for a system button slot. 'default' (unset) -> slot default / global."""
        v = await self.get_setting(f"style:{slot}")
        if v is None or v == "default":
            g = await self.get_style()
            if g is None:
                return None
            return SLOT_DEFAULTS.get(slot) or g
        return None if v == "none" else v

    async def set_slot_style(self, slot: str, style: str) -> None:
        if slot not in SLOTS or (style not in VALID_STYLES and style != "default"):
            raise ValueError((slot, style))
        await self.set_setting(f"style:{slot}", style)

    async def styles(self) -> dict[str, Optional[str]]:
        d = {slot: await self.get_slot_style(slot) for slot in SLOTS}
        d["default"] = await self.get_style()
        return d

    # ---------- users ----------
    async def upsert_user(self, uid: int, username: str | None, first_name: str | None) -> bool:
        """Returns True if user is new."""
        now = _now()
        # atomic, race-free: INSERT OR IGNORE tells us if the user is new
        cur = await self.conn.execute(
            "INSERT OR IGNORE INTO users(id,username,first_name,joined_at,last_seen) VALUES(?,?,?,?,?)",
            (uid, username, first_name, now, now))
        new = cur.rowcount == 1
        if not new:
            await self.conn.execute(
                "UPDATE users SET username=?, first_name=?, last_seen=?, blocked=0 WHERE id=?",
                (username, first_name, now, uid))
        await self.conn.commit()
        return new

    async def get_user(self, uid: int):
        return await self._one("SELECT * FROM users WHERE id=?", (uid,))

    async def is_banned(self, uid: int) -> bool:
        row = await self._one("SELECT banned FROM users WHERE id=?", (uid,))
        return bool(row and row["banned"])

    async def set_banned(self, uid: int, banned: bool) -> bool:
        return (await self._exec("UPDATE users SET banned=? WHERE id=?", (int(banned), uid))) > 0

    async def mark_blocked(self, uid: int) -> None:
        await self._exec("UPDATE users SET blocked=1 WHERE id=?", (uid,))

    async def user_stats(self) -> dict[str, int]:
        day = _now() - 86400
        row = await self._one(
            "SELECT COUNT(*) total, "
            "SUM(CASE WHEN blocked=1 THEN 1 ELSE 0 END) blocked, "
            "SUM(CASE WHEN banned=1 THEN 1 ELSE 0 END) banned, "
            "SUM(CASE WHEN joined_at>=? THEN 1 ELSE 0 END) new_today, "
            "SUM(CASE WHEN last_seen>=? THEN 1 ELSE 0 END) active_today FROM users",
            (day, day),
        )
        return {k: int(row[k] or 0) for k in ("total", "blocked", "banned", "new_today", "active_today")}

    async def broadcast_targets(self, after_id: int, limit: int) -> list[int]:
        rows = await self._all(
            "SELECT id FROM users WHERE blocked=0 AND banned=0 AND id>? ORDER BY id LIMIT ?",
            (after_id, limit),
        )
        return [r["id"] for r in rows]

    async def count_targets(self) -> int:
        row = await self._one("SELECT COUNT(*) c FROM users WHERE blocked=0 AND banned=0")
        return row["c"]

    # ---------- files ----------
    async def add_file(self, file_id: str, file_type: str, title: str = "", caption: str = "") -> dict:
        for _ in range(10):
            code = gen_code()
            try:
                fid = await self._insert(
                    "INSERT INTO files(code,file_id,file_type,title,caption,created_at) VALUES(?,?,?,?,?,?)",
                    (code, file_id, file_type, title, caption, _now()),
                )
                return dict(await self.get_file(fid))
            except aiosqlite.IntegrityError:
                continue
        raise RuntimeError("could not generate unique code")

    async def get_file(self, fid: int):
        return await self._one("SELECT * FROM files WHERE id=?", (fid,))

    async def get_file_by_code(self, code: str):
        return await self._one("SELECT * FROM files WHERE code=?", (code,))

    async def update_file(self, fid: int, **fields: Any) -> None:
        allowed = {"title", "caption", "file_id", "file_type", "preview_file_id", "preview_type", "preview_caption"}
        keys = [k for k in fields if k in allowed]
        if not keys:
            return
        sets = ", ".join(f"{k}=?" for k in keys)
        await self._exec(f"UPDATE files SET {sets} WHERE id=?", (*[fields[k] for k in keys], fid))

    async def delete_file(self, fid: int) -> None:
        await self._exec("DELETE FROM files WHERE id=?", (fid,))

    async def list_files(self, page: int, per_page: int = 8) -> tuple[list, int]:
        total = (await self._one("SELECT COUNT(*) c FROM files"))["c"]
        rows = await self._all(
            "SELECT * FROM files ORDER BY id DESC LIMIT ? OFFSET ?", (per_page, page * per_page)
        )
        return rows, total

    async def inc_download(self, fid: int) -> None:
        await self._exec("UPDATE files SET downloads=downloads+1 WHERE id=?", (fid,))

    async def files_stats(self) -> dict[str, int]:
        r = await self._one("SELECT COUNT(*) c, COALESCE(SUM(downloads),0) d FROM files")
        v = await self._one(
            "SELECT SUM(CASE WHEN value=1 THEN 1 ELSE 0 END) l, "
            "SUM(CASE WHEN value=-1 THEN 1 ELSE 0 END) dl FROM votes"
        )
        return {"files": r["c"], "downloads": r["d"], "likes": int(v["l"] or 0), "dislikes": int(v["dl"] or 0)}

    # ---------- votes ----------
    async def vote(self, fid: int, uid: int, value: int) -> tuple[int, int, int]:
        """Toggle/switch a vote. Returns (likes, dislikes, resulting_vote)."""
        assert value in (1, -1)
        # same vote again = remove it (atomic: no SELECT-then-write race)
        cur = await self.conn.execute("DELETE FROM votes WHERE file_id=? AND user_id=? AND value=?",
                                      (fid, uid, value))
        if cur.rowcount:
            result = 0
        else:
            await self.conn.execute(
                "INSERT INTO votes(file_id,user_id,value) VALUES(?,?,?) "
                "ON CONFLICT(file_id,user_id) DO UPDATE SET value=excluded.value",
                (fid, uid, value),
            )
            result = value
        await self.conn.commit()
        likes, dislikes = await self.vote_counts(fid)
        return likes, dislikes, result

    async def vote_counts(self, fid: int) -> tuple[int, int]:
        r = await self._one(
            "SELECT SUM(CASE WHEN value=1 THEN 1 ELSE 0 END) l, "
            "SUM(CASE WHEN value=-1 THEN 1 ELSE 0 END) d FROM votes WHERE file_id=?",
            (fid,),
        )
        return int(r["l"] or 0), int(r["d"] or 0)

    async def add_channel_post(self, fid: int, chat_id: int, message_id: int, full_url: str | None = None,
                               kind: str = "file") -> None:
        await self._exec(
            "INSERT OR IGNORE INTO channel_posts(file_id,chat_id,message_id,full_url,kind) VALUES(?,?,?,?,?)",
            (fid, chat_id, message_id, full_url, kind),
        )

    async def delete_channel_post(self, chat_id: int, message_id: int) -> None:
        await self._exec("DELETE FROM channel_posts WHERE chat_id=? AND message_id=?", (chat_id, message_id))

    async def channel_posts(self, fid: int) -> list:
        return await self._all("SELECT * FROM channel_posts WHERE file_id=?", (fid,))

    # ---------- forced-join channels ----------
    async def add_channel(self, chat_id: int, title: str, url: str) -> None:
        await self._exec(
            "INSERT INTO channels(chat_id,title,url) VALUES(?,?,?) "
            "ON CONFLICT(chat_id) DO UPDATE SET title=excluded.title, url=excluded.url",
            (chat_id, title, url),
        )
        self._channels = None

    async def list_channels(self) -> list:
        if self._channels is None:
            self._channels = [dict(r) for r in await self._all("SELECT * FROM channels ORDER BY id")]
        return self._channels

    async def delete_channel(self, cid: int) -> None:
        await self._exec("DELETE FROM channels WHERE id=?", (cid,))
        self._channels = None

    # ---------- custom buttons ----------
    async def add_button(self, text: str, kind: str, response: str = "",
                         from_chat: int | None = None, message_id: int | None = None) -> int:
        assert kind in ("text", "url", "message")
        pos = (await self._one("SELECT COALESCE(MAX(position),0)+1 p FROM buttons"))["p"]
        return await self._insert(
            "INSERT INTO buttons(text,kind,response,from_chat,message_id,position) VALUES(?,?,?,?,?,?)",
            (text, kind, response, from_chat, message_id, pos),
        )

    async def list_buttons(self) -> list:
        return await self._all("SELECT * FROM buttons ORDER BY position, id")

    async def get_button(self, bid: int):
        return await self._one("SELECT * FROM buttons WHERE id=?", (bid,))

    async def get_button_by_text(self, text: str):
        return await self._one("SELECT * FROM buttons WHERE text=? AND kind!='url'", (text,))

    async def update_button(self, bid: int, **fields: Any) -> None:
        allowed = {"text", "kind", "response", "from_chat", "message_id", "style"}
        keys = [k for k in fields if k in allowed]
        if keys:
            sets = ", ".join(f"{k}=?" for k in keys)
            await self._exec(f"UPDATE buttons SET {sets} WHERE id=?", (*[fields[k] for k in keys], bid))

    async def delete_button(self, bid: int) -> None:
        await self._exec("DELETE FROM buttons WHERE id=?", (bid,))

    async def move_button(self, bid: int, direction: int) -> None:
        """direction -1 = up, +1 = down. Swaps with neighbour, renormalising positions."""
        btns = await self.list_buttons()
        ids = [b["id"] for b in btns]
        if bid not in ids:
            return
        i = ids.index(bid)
        j = i + direction
        if 0 <= j < len(ids):
            ids[i], ids[j] = ids[j], ids[i]
        for pos, b in enumerate(ids, start=1):
            await self.conn.execute("UPDATE buttons SET position=? WHERE id=?", (pos, b))
        await self.conn.commit()

    # ---------- broadcasts ----------
    async def create_broadcast(self, admin_id: int, from_chat: int, message_id: int,
                               mode: str, markup: list | None) -> int:
        total = await self.count_targets()
        return await self._insert(
            "INSERT INTO broadcasts(admin_id,from_chat,message_id,mode,markup,total,created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (admin_id, from_chat, message_id, mode, json.dumps(markup) if markup else None, total, _now()),
        )

    async def get_broadcast(self, bid: int):
        return await self._one("SELECT * FROM broadcasts WHERE id=?", (bid,))

    async def running_broadcasts(self) -> list:
        return await self._all("SELECT * FROM broadcasts WHERE status IN ('running','paused') ORDER BY id")

    async def save_broadcast_progress(self, bid: int, cursor: int, sent: int, failed: int, blocked: int) -> None:
        await self._exec(
            "UPDATE broadcasts SET cursor=?, sent=?, failed=?, blocked=? WHERE id=?",
            (cursor, sent, failed, blocked, bid),
        )

    async def set_broadcast_status(self, bid: int, status: str) -> None:
        fin = _now() if status in ("done", "cancelled", "failed") else None
        await self._exec("UPDATE broadcasts SET status=?, finished_at=COALESCE(?,finished_at) WHERE id=?",
                         (status, fin, bid))

    async def set_broadcast_progress_msg(self, bid: int, msg_id: int) -> None:
        await self._exec("UPDATE broadcasts SET progress_msg=? WHERE id=?", (msg_id, bid))

    # ---------- backup ----------
    async def backup_to(self, dest: str) -> None:
        """Consistent online backup (works with WAL)."""
        async with aiosqlite.connect(dest) as dst:
            await self.conn.backup(dst)
