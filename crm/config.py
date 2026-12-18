import os
from pathlib import Path

# Усі налаштування CRM мають префікс CRM_, щоб не плутатися з налаштуваннями пошуку
P = "CRM_"
CRM_DIR = Path(__file__).resolve().parent


def _bool(name: str, default: bool) -> bool:
    v = os.getenv(P + name)
    if v is None or v == "":
        return default
    return v.strip().lower() in ("1", "true", "yes", "on", "так")


def _ids(name: str) -> set[int]:
    raw = os.getenv(P + name, "")
    out = set()
    for part in raw.replace(";", ",").split(","):
        part = part.strip()
        if part:
            out.add(int(part))
    return out


class Settings:
    # Telegram
    BOT_TOKEN: str = os.getenv(P + "BOT_TOKEN", "").strip()
    # Якщо не порожньо — бот реагує лише на групи з цими chat_id
    ALLOWED_CHAT_IDS: set[int] = _ids("ALLOWED_CHAT_IDS")
    # Якщо задано (наприклад "#задача") — задача створюється лише коли в повідомленні є це слово
    TASK_TRIGGER: str = os.getenv(P + "TASK_TRIGGER", "").strip()
    BOT_REPLY_IN_GROUP: bool = _bool("BOT_REPLY_IN_GROUP", True)
    NOTIFY_GROUP_ON_DONE: bool = _bool("NOTIFY_GROUP_ON_DONE", True)
    NOTIFY_GROUP_ON_TRANSFER: bool = _bool("NOTIFY_GROUP_ON_TRANSFER", True)

    # CRM
    PUBLIC_URL: str = os.getenv(P + "PUBLIC_URL", "").rstrip("/")
    ADMIN_LOGIN: str = os.getenv(P + "ADMIN_LOGIN", "admin")
    ADMIN_PASSWORD: str = os.getenv(P + "ADMIN_PASSWORD", "")
    DB_PATH: str = os.getenv(P + "DB_PATH", str(CRM_DIR / "data" / "crm.db"))
    SESSION_DAYS: int = int(os.getenv(P + "SESSION_DAYS", "30"))
    COOKIE_SECURE: bool = _bool("COOKIE_SECURE", False)
    # Пошук, Excel і пропозиції доступні лише після входу в CRM
    PROTECT_SITE: bool = _bool("PROTECT_SITE", True)


settings = Settings()
