import logging
import os
from dataclasses import dataclass, field

from dotenv import load_dotenv

load_dotenv()


def _ids(raw: str) -> set[int]:
    return {int(x) for x in raw.replace(" ", "").split(",") if x.strip().lstrip("-").isdigit()}


def _db_path() -> str:
    vol = os.getenv("RAILWAY_VOLUME_MOUNT_PATH")
    p = os.getenv("DB_PATH") or (os.path.join(vol, "bot.db") if vol else "/data/bot.db")
    d = os.path.dirname(p) or "."
    try:
        os.makedirs(d, exist_ok=True)
        t = os.path.join(d, ".w"); open(t, "w").close(); os.remove(t)
        return p
    except OSError:
        logging.getLogger(__name__).warning(
            "DB_PATH %s is not writable; falling back to /tmp/bot.db (DATA WILL BE LOST ON RESTART)", p)
        return "/tmp/bot.db"


@dataclass
class Config:
    bot_token: str = field(default_factory=lambda: os.getenv("BOT_TOKEN", "").strip())
    admin_ids: set[int] = field(default_factory=lambda: _ids(os.getenv("ADMIN_IDS", "")))
    db_path: str = field(default_factory=lambda: _db_path())
    channel_username: str = field(default_factory=lambda: os.getenv("CHANNEL_USERNAME", "DARK_MUSIC78").lstrip("@"))
    # broadcast rate, messages per second (Telegram global limit ~30/s; keep margin)
    broadcast_rate: float = field(default_factory=lambda: float(os.getenv("BROADCAST_RATE", "25")))
    log_level: str = field(default_factory=lambda: os.getenv("LOG_LEVEL", "INFO"))


config = Config()
