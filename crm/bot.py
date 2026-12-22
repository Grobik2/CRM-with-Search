"""
Telegram-бот: слухає групу (long polling, публічна адреса не потрібна).

Повідомлення в групі, де відмічено людину (@username або згадка без юзернейма),
стає задачею в CRM для кожної відміченої людини.
"""
import asyncio
import html
import logging
import re
from datetime import date

import httpx

from . import db, project_store
from .config import settings

log = logging.getLogger("bot")

STATUS_UA = {"new": "Нова", "in_progress": "В роботі", "done": "Виконано"}

HELP = ("/my — ваші відкриті задачі\n"
        "/pass 12 @olha причина — передати задачу #12 іншій людині\n"
        "/pass all @olha захворів — передати всі ваші відкриті задачі")


# ---------- текстові утиліти (Telegram рахує offset у UTF-16) ----------

def utf16_slice(text: str, offset: int, length: int) -> str:
    b = text.encode("utf-16-le")
    return b[offset * 2:(offset + length) * 2].decode("utf-16-le", errors="ignore")


def remove_utf16_ranges(text: str, ranges: list[tuple[int, int]]) -> str:
    b = text.encode("utf-16-le")
    parts, pos = [], 0
    for off, ln in sorted(ranges):
        if off > pos:
            parts.append(b[pos * 2:off * 2])
        pos = max(pos, off + ln)
    parts.append(b[pos * 2:])
    return b"".join(parts).decode("utf-16-le", errors="ignore")


DUE_RE = re.compile(r"(?:до|дедлайн|deadline|термін)\s*:?\s*(\d{1,2})[./](\d{1,2})(?:[./](\d{2,4}))?",
                    re.IGNORECASE)


def parse_due(text: str, today: date | None = None) -> str | None:
    """'до 20.12', 'дедлайн 05.01.2027' -> '2026-12-20'"""
    today = today or date.today()
    m = DUE_RE.search(text)
    if not m:
        return None
    d, mth, y = int(m.group(1)), int(m.group(2)), m.group(3)
    try:
        if y:
            yy = int(y)
            if yy < 100:
                yy += 2000
            return date(yy, mth, d).isoformat()
        dt = date(today.year, mth, d)
        if dt < today:
            dt = date(today.year + 1, mth, d)
        return dt.isoformat()
    except ValueError:
        return None


def full_name(u: dict) -> str:
    name = " ".join(x for x in (u.get("first_name"), u.get("last_name")) if x)
    return name or (("@" + u["username"]) if u.get("username") else str(u.get("id", "")))


def message_link(chat: dict, message_id: int) -> str | None:
    if chat.get("username"):
        return f"https://t.me/{chat['username']}/{message_id}"
    cid = str(chat.get("id", ""))
    if cid.startswith("-100"):
        return f"https://t.me/c/{cid[4:]}/{message_id}"
    return None  # у звичайних (не супер-) групах посилань на повідомлення немає


def task_url(task_id: int) -> str | None:
    return f"{settings.PUBLIC_URL}/#task-{task_id}" if settings.PUBLIC_URL else None


# ---------- робота з базою ----------

def remember_tg_user(u: dict, dm_chat_id: int | None = None):
    if not u or u.get("is_bot"):
        return
    project_store.ex(
        """INSERT INTO tg_users(id,username,first_name,last_name,dm_chat_id,last_seen)
           VALUES(?,?,?,?,?,?)
           ON CONFLICT(id) DO UPDATE SET
             username=COALESCE(excluded.username, tg_users.username),
             first_name=COALESCE(excluded.first_name, tg_users.first_name),
             last_name=COALESCE(excluded.last_name, tg_users.last_name),
             dm_chat_id=COALESCE(excluded.dm_chat_id, tg_users.dm_chat_id),
             last_seen=excluded.last_seen""",
        (u["id"], u.get("username"), u.get("first_name"), u.get("last_name"), dm_chat_id, db.now()))
    # Автоприв'язка: у користувача CRM вказано @username, але ще немає Telegram ID
    if u.get("username"):
        crm = project_store.q1("SELECT * FROM users WHERE tg_user_id IS NULL AND lower(tg_username)=?",
                    (u["username"].lower(),))
        if crm and not project_store.q1("SELECT id FROM users WHERE tg_user_id=?", (u["id"],)):
            project_store.ex("UPDATE users SET tg_user_id=? WHERE id=?", (u["id"], crm["id"]))
            crm["tg_user_id"] = u["id"]
            db.assign_pending_tasks(crm)


def find_crm_user(tg_id: int | None, username: str | None) -> dict | None:
    if tg_id:
        u = project_store.q1("SELECT * FROM users WHERE tg_user_id=? AND active=1", (tg_id,))
        if u:
            return u
    if username:
        un = username.lower()
        u = project_store.q1("SELECT * FROM users WHERE lower(tg_username)=? AND active=1", (un,))
        if u:
            return u
        t = project_store.q1("SELECT id FROM tg_users WHERE lower(username)=?", (un,))
        if t:
            return project_store.q1("SELECT * FROM users WHERE tg_user_id=? AND active=1", (t["id"],))
    return None


def dm_chat_for_user(user: dict | None) -> int | None:
    if not user or not user.get("tg_user_id"):
        return None
    t = project_store.q1("SELECT dm_chat_id FROM tg_users WHERE id=?", (user["tg_user_id"],))
    return t["dm_chat_id"] if t else None


# ---------- бот ----------

class TelegramBot:
    def __init__(self, token: str):
        self.token = token
        self.base = f"https://api.telegram.org/bot{token}"
        self.me: dict = {}
        self.client = httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=15.0))
        self._stop = False
        self.transfer_fn = None  # main.do_transfer, задається при запуску

    async def api(self, method: str, **params):
        r = await self.client.post(f"{self.base}/{method}", json=params)
        data = r.json()
        if not data.get("ok"):
            raise RuntimeError(f"{method}: {data.get('description')}")
        return data["result"]

    async def send(self, chat_id: int, text: str, reply_to: int | None = None):
        params = {"chat_id": chat_id, "text": text, "parse_mode": "HTML",
                  "disable_web_page_preview": True}
        if reply_to:
            params["reply_parameters"] = {"message_id": reply_to, "allow_sending_without_reply": True}
        try:
            return await self.api("sendMessage", **params)
        except Exception as e:
            log.warning("Не вдалося надіслати повідомлення в %s: %s", chat_id, e)

    # --- цикл опитування ---
    async def run(self):
        while not self._stop:
            try:
                self.me = await self.api("getMe")
                log.info("Бот запущено: @%s", self.me.get("username"))
                break
            except Exception as e:
                log.error("getMe не вдався (%s), повтор через 10 с", e)
                await asyncio.sleep(10)
        await self.api("deleteWebhook")
        offset = int(project_store.kv_get("tg_offset", 0))
        while not self._stop:
            try:
                from . import licensing
                if not await asyncio.to_thread(licensing.writable):
                    await asyncio.sleep(60)
                    continue
                updates = await self.api("getUpdates", offset=offset, timeout=30,
                                         allowed_updates=["message"])
                for upd in updates:
                    if not await asyncio.to_thread(licensing.writable):
                        break
                    offset = upd["update_id"] + 1
                    try:
                        await self.handle_update(upd)
                    except Exception:
                        log.exception("Помилка обробки оновлення %s", upd.get("update_id"))
                    project_store.kv_set("tg_offset", offset)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning("getUpdates: %s", e)
                await asyncio.sleep(5)

    async def close(self):
        self._stop = True
        await self.client.aclose()

    # --- обробка повідомлень ---
    async def handle_update(self, upd: dict):
        msg = upd.get("message")
        if not msg:
            return
        chat = msg["chat"]
        sender = msg.get("from") or {}
        text = msg.get("text") or msg.get("caption") or ""

        if chat["type"] == "private":
            remember_tg_user(sender, dm_chat_id=chat["id"])
            await self.handle_private(msg, text)
            return

        if chat["type"] not in ("group", "supergroup"):
            return

        remember_tg_user(sender)
        cmd = text.split()[0].split("@")[0].lower() if text.startswith("/") else ""
        if cmd == "/chatid":
            await self.send(chat["id"], f"ID цього чату: <code>{chat['id']}</code>", msg["message_id"])
            return

        if settings.ALLOWED_CHAT_IDS and chat["id"] not in settings.ALLOWED_CHAT_IDS:
            return
        await self.handle_group_message(msg, text)

    async def handle_private(self, msg: dict, text: str):
        chat_id = msg["chat"]["id"]
        sender = msg.get("from") or {}
        cmd = text.split()[0].lower() if text else ""
        crm = find_crm_user(sender.get("id"), sender.get("username"))

        if cmd in ("/my", "/tasks", "/мої"):
            if not crm:
                await self.send(chat_id, "Ваш Telegram ще не прив'язаний до CRM. "
                                         f"Передайте адміністратору ваш ID: <code>{sender.get('id')}</code>")
                return
            rows = project_store.q("SELECT * FROM tasks WHERE assignee_id=? AND status!='done' "
                        "ORDER BY COALESCE(due_date,'9999'), id LIMIT 30", (crm["id"],))
            if not rows:
                await self.send(chat_id, "🎉 Відкритих задач немає.")
                return
            lines = ["<b>Ваші відкриті задачі:</b>"]
            for t in rows:
                due = f" · до {t['due_date'][8:10]}.{t['due_date'][5:7]}" if t["due_date"] else ""
                lines.append(f"• #{t['id']} {html.escape(t['title'])} — {STATUS_UA[t['status']]}{due}")
            await self.send(chat_id, "\n".join(lines))
            return

        if cmd in ("/pass", "/передати"):
            await self.handle_pass(msg, text, crm)
            return

        if crm:
            await self.send(chat_id, f"Привіт, {html.escape(crm['name'])}! Ви підключені до CVIT CRM.\n"
                                     "Сюди приходитимуть нові задачі для вас.\n\n"
                                     + HELP)
        else:
            await self.send(chat_id, "Привіт! Я бот CVIT CRM.\n"
                                     f"Ваш Telegram ID: <code>{sender.get('id')}</code>\n"
                                     "Передайте його адміністратору, щоб прив'язати акаунт.")

    def extract_mentions(self, msg: dict, text: str) -> tuple[list[dict], list[tuple[int, int]]]:
        entities = msg.get("entities") or msg.get("caption_entities") or []
        my_name = (self.me.get("username") or "").lower()
        mentions, ranges, seen = [], [], set()
        for e in entities:
            if e["type"] == "mention":
                uname = utf16_slice(text, e["offset"], e["length"]).lstrip("@")
                ranges.append((e["offset"], e["length"]))
                if not uname or uname.lower() == my_name:
                    continue
                key = f"u:{uname.lower()}"
                if key not in seen:
                    seen.add(key)
                    mentions.append({"id": None, "username": uname, "label": "@" + uname})
            elif e["type"] == "text_mention" and e.get("user"):
                u = e["user"]
                ranges.append((e["offset"], e["length"]))
                if u.get("is_bot"):
                    continue
                remember_tg_user(u)
                key = f"id:{u['id']}"
                if key not in seen:
                    seen.add(key)
                    mentions.append({"id": u["id"], "username": u.get("username"),
                                     "label": full_name(u)})
        return mentions, ranges

    async def handle_group_message(self, msg: dict, text: str):
        if not text:
            return
        if settings.TASK_TRIGGER and settings.TASK_TRIGGER.lower() not in text.lower():
            return
        mentions, ranges = self.extract_mentions(msg, text)
        if not mentions:
            return

        chat = msg["chat"]
        sender = msg.get("from") or {}
        clean = remove_utf16_ranges(text, ranges)
        if settings.TASK_TRIGGER:
            clean = re.sub(re.escape(settings.TASK_TRIGGER), "", clean, flags=re.IGNORECASE)
        clean = re.sub(r"[ \t]+", " ", clean).strip(" ,:-—\n")
        # прибрати зв'язки, що лишились від тегів: "@a і @b — зробіть" -> "зробіть"
        clean = re.sub(r"^(?:(?:і|й|та|и|and|&|,|—|-|:)\s*)+", "", clean, flags=re.IGNORECASE).strip()

        reply = msg.get("reply_to_message") or {}
        reply_text = (reply.get("text") or reply.get("caption") or "").strip()
        description = clean
        if reply_text:
            who = full_name(reply.get("from") or {})
            description = (clean + "\n\n" if clean else "") + f"У відповідь на повідомлення {who}:\n«{reply_text}»"
        title_src = clean or reply_text or "Задача з Telegram"
        title = title_src.splitlines()[0].strip()
        if len(title) > 120:
            title = title[:117].rstrip() + "…"
        if title_src.strip() == title and not reply_text:
            description = ""  # увесь текст уже в заголовку

        due = parse_due(text)
        author = find_crm_user(sender.get("id"), sender.get("username"))
        link = message_link(chat, msg["message_id"])

        report = []
        for m in mentions:
            crm = find_crm_user(m["id"], m["username"])
            key = f"id:{m['id']}" if m["id"] else f"u:{m['username'].lower()}"
            task_id = db.create_task(
                title=title, description=description or None, status="new",
                assignee_id=crm["id"] if crm else None,
                pending_tg_key=None if crm else key,
                pending_label=None if crm else m["label"],
                author_id=author["id"] if author else None,
                author_name=full_name(sender),
                source="telegram", tg_chat_id=chat["id"], tg_chat_title=chat.get("title"),
                tg_message_id=msg["message_id"], tg_link=link, due_date=due)
            report.append((task_id, crm, m))

            # Особисте сповіщення виконавцю
            dm = dm_chat_for_user(crm)
            if dm:
                lines = [f"📌 <b>Нова задача #{task_id}</b> від {html.escape(full_name(sender))}",
                         html.escape(title)]
                if due:
                    lines.append(f"⏰ до {due[8:10]}.{due[5:7]}.{due[:4]}")
                if link:
                    lines.append(f'<a href="{link}">Повідомлення в групі</a>')
                if task_url(task_id):
                    lines.append(f'<a href="{task_url(task_id)}">Відкрити в CRM</a>')
                await self.send(dm, "\n".join(lines))

        if settings.BOT_REPLY_IN_GROUP:
            lines = []
            for task_id, crm, m in report:
                if crm:
                    lines.append(f"📌 Задача #{task_id} → {html.escape(crm['name'])}")
                else:
                    lines.append(f"⚠️ Задача #{task_id}: {html.escape(m['label'])} — акаунт ще не прив'язано до CRM, "
                                 "задача чекає на розподіл")
            if due:
                lines.append(f"⏰ Термін: {due[8:10]}.{due[5:7]}.{due[:4]}")
            await self.send(chat["id"], "\n".join(lines), msg["message_id"])

    async def handle_pass(self, msg: dict, text: str, crm: dict | None):
        chat_id = msg["chat"]["id"]
        if not crm:
            await self.send(chat_id, "Ваш Telegram ще не прив'язаний до CRM.")
            return
        if not self.transfer_fn:
            return
        # кому: @username або згадка людини без юзернейма
        to_user, ranges = None, []
        for e in msg.get("entities") or []:
            if e["type"] == "mention":
                to_user = to_user or find_crm_user(None, utf16_slice(text, e["offset"], e["length"]).lstrip("@"))
                ranges.append((e["offset"], e["length"]))
            elif e["type"] == "text_mention" and e.get("user"):
                to_user = to_user or find_crm_user(e["user"]["id"], e["user"].get("username"))
                ranges.append((e["offset"], e["length"]))
            elif e["type"] == "bot_command":
                ranges.append((e["offset"], e["length"]))
        rest = remove_utf16_ranges(text, ranges).split()
        if not ranges or len(ranges) < 2 and not to_user:
            await self.send(chat_id, "Формат:\n/pass 12 @olha причина\n/pass all @olha причина")
            return
        if not to_user:
            await self.send(chat_id, "Не знайшов цю людину в CRM. Перевірте @username.")
            return
        if to_user["id"] == crm["id"]:
            await self.send(chat_id, "Це ви самі 🙂")
            return
        ids, words = [], []
        for w in rest:
            w2 = w.lstrip("#").rstrip(",")
            if w2.isdigit() and not words:
                ids.append(int(w2))
            elif w2.lower() in ("all", "усі", "всі", "все") and not words and not ids:
                ids = [t["id"] for t in project_store.q("SELECT id FROM tasks WHERE assignee_id=? AND status!='done'",
                                             (crm["id"],))]
                if not ids:
                    await self.send(chat_id, "У вас немає відкритих задач.")
                    return
            else:
                words.append(w)
        if not ids:
            await self.send(chat_id, "Вкажіть номер задачі або all.\nНаприклад: /pass 12 @olha")
            return
        reason = " ".join(words)
        done, bad = [], []
        for tid in ids:
            t = db.get_task(tid)
            allowed = t and (crm["role"] == "admin" or t["assignee_id"] == crm["id"] or t["author_id"] == crm["id"])
            if not allowed or t["assignee_id"] == to_user["id"]:
                bad.append(tid)
                continue
            self.transfer_fn(t, to_user, crm, reason)
            done.append(tid)
        lines = []
        if done:
            lines.append(f"🔁 Передано → {html.escape(to_user['name'])}: " + ", ".join(f"#{i}" for i in done))
        if bad:
            lines.append("Не вдалося: " + ", ".join(f"#{i}" for i in bad) + " (немає доступу або вже в цієї людини)")
        await self.send(chat_id, "\n".join(lines))

    async def notify_transfer(self, task: dict, old_assignee_id: int | None, old_name: str,
                              actor: dict, reason: str = ""):
        reason_line = f"\nПричина: {html.escape(reason)}" if reason else ""
        # новому виконавцю — в особисті
        new_user = project_store.q1("SELECT * FROM users WHERE id=?", (task["assignee_id"],))
        dm = dm_chat_for_user(new_user)
        if dm and task["assignee_id"] != actor["id"]:
            who = html.escape(old_name)
            if actor["name"] != old_name:
                who += f", передав(ла) {html.escape(actor['name'])}"
            lines = [f"🔁 <b>Вам передали задачу #{task['id']}</b> (від {who})", html.escape(task["title"])]
            if task.get("due_date"):
                d = task["due_date"]
                lines.append(f"⏰ до {d[8:10]}.{d[5:7]}.{d[:4]}")
            if task.get("tg_link"):
                lines.append(f'<a href="{task["tg_link"]}">Повідомлення в групі</a>')
            if task_url(task["id"]):
                lines.append(f'<a href="{task_url(task["id"])}">Відкрити в CRM</a>')
            await self.send(dm, "\n".join(lines) + reason_line)
        # попередньому виконавцю, якщо передав не він сам
        if old_assignee_id and old_assignee_id != actor["id"]:
            old_user = project_store.q1("SELECT * FROM users WHERE id=?", (old_assignee_id,))
            dm_old = dm_chat_for_user(old_user)
            if dm_old:
                await self.send(dm_old, f"Задачу #{task['id']} «{html.escape(task['title'])}» передано "
                                        f"{html.escape(task['assignee_name'] or '')} ({html.escape(actor['name'])})")
        # у групу — відповіддю на початкове повідомлення, з тегом нового виконавця
        if settings.NOTIFY_GROUP_ON_TRANSFER and task.get("tg_chat_id"):
            name = html.escape(task["assignee_name"] or "")
            if new_user and new_user.get("tg_user_id"):
                name = f'<a href="tg://user?id={new_user["tg_user_id"]}">{name}</a>'
            await self.send(task["tg_chat_id"],
                            f"🔁 Задачу #{task['id']} передано: {html.escape(old_name)} → {name}{reason_line}",
                            task.get("tg_message_id"))

    # --- сповіщення з боку CRM ---
    async def notify_done(self, task: dict, by_name: str):
        if not settings.NOTIFY_GROUP_ON_DONE or not task.get("tg_chat_id"):
            return
        await self.send(task["tg_chat_id"],
                        f"✅ Задачу #{task['id']} виконано ({html.escape(by_name)})",
                        task.get("tg_message_id"))

    async def notify_assigned(self, task: dict, by_name: str):
        assignee = project_store.q1("SELECT * FROM users WHERE id=?", (task["assignee_id"],)) if task.get("assignee_id") else None
        dm = dm_chat_for_user(assignee)
        if not dm:
            return
        lines = [f"📌 <b>Вам призначено задачу #{task['id']}</b> ({html.escape(by_name)})",
                 html.escape(task["title"])]
        if task.get("due_date"):
            d = task["due_date"]
            lines.append(f"⏰ до {d[8:10]}.{d[5:7]}.{d[:4]}")
        if task_url(task["id"]):
            lines.append(f'<a href="{task_url(task["id"])}">Відкрити в CRM</a>')
        await self.send(dm, "\n".join(lines))

    async def notify_comment(self, task: dict, author_name: str, text: str, author_id: int):
        if not task.get("assignee_id") or task["assignee_id"] == author_id:
            return
        assignee = project_store.q1("SELECT * FROM users WHERE id=?", (task["assignee_id"],))
        dm = dm_chat_for_user(assignee)
        if dm:
            await self.send(dm, f"💬 Коментар до задачі #{task['id']} від {html.escape(author_name)}:\n"
                                f"{html.escape(text[:500])}")
