"""Opt-in Telegram delivery shared by the server and the independent watcher."""
import logging
import os
import re

import httpx

from .company import COMPANY

logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
ISSUES = {
    "disk": "Мало місця на диску CRM",
    "cpu": "Тривале навантаження процесора від 95%",
    "ram": "Використання пам’яті від 95%",
    "db": "Одна або кілька баз недоступні",
    "external": "Помилка зовнішньої копії CRM. Перевірте диск і доступ Windows",
    "backup": "Немає свіжої завершеної щоденної копії",
    "sync": "Не вдалося оновити прайси",
    "monitor": "Збій збору показників CRM",
    "offline": "Сервер CRM не відповідає",
}


RECOVERED = {
    "disk": "Вільного місця достатньо", "ram": "Навантаження пам’яті знизилось",
    "cpu": "Навантаження процесора знизилось", "db": "Бази доступні",
    "external": "Збій зовнішньої копії більше не фіксується",
    "backup": "Щоденна копія актуальна", "sync": "Прайси оновлено",
    "monitor": "Збір показників працює", "offline": "Сервер CRM знову відповідає",
}


class Alerts:
    def __init__(self):
        self.token = os.getenv("CRM_MONITOR_BOT_TOKEN", "").strip()
        self.chat = os.getenv("CRM_MONITOR_CHAT_ID", "").strip()
        self.state = "off"
        if self.token or self.chat:
            self.state = "ready" if (re.fullmatch(r"[0-9]+:[a-zA-Z0-9_-]+", self.token)
                                     and re.fullmatch(r"-?[1-9][0-9]*", self.chat)) else "invalid"
        self.sent = set()
        self.runs = {}

    async def send(self, message):
        async with httpx.AsyncClient(timeout=8, trust_env=False) as client:
            response = await client.post("https://api.telegram.org/bot" + self.token + "/sendMessage",
                                         json={"chat_id": self.chat, "text": message})
            return response.is_success and response.json().get("ok") is True

    async def tick(self, issues):
        if self.state in ("off", "invalid"):
            return
        self.runs = {k: self.runs.get(k, 0) + 1 for k in issues}
        active = {k for k, n in self.runs.items() if n >= (3 if k in ("cpu", "ram") else 2)}
        active |= self.sent & issues
        if "monitor" in issues:
            active |= self.sent
        if active == self.sent:
            if self.state == "failed":
                self.state = "ready"
            return
        lines = ["CVIT CRM · " + COMPANY]
        lines += ["Увага · " + ISSUES[k] for k in sorted(active - self.sent)]
        lines += ["Відновлено · " + RECOVERED[k] for k in sorted(self.sent - active)]
        try:
            if await self.send("\n".join(lines)):
                self.state, self.sent = "sent", active
                return
        except Exception:
            pass
        self.state = "failed"
