"""Read-only project brief. The optional model classifies the user's question only."""
from datetime import date, timedelta
import re

from pydantic import BaseModel, ConfigDict, Field

import project_views
from . import project_store as db

TOPICS = {
    "focus": "Потребують уваги",
    "late": "Минула дата виконання",
    "week": "Терміни на найближчі 7 днів",
    "quotes": "КП, що спливають або вже втратили чинність",
    "priority": "Високий і терміновий пріоритет",
    "undated": "Без дати виконання",
}


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)
    text: str = Field(min_length=2, max_length=320)
    use_ai: bool = False


def classify(question, engine):
    if question.use_ai and engine.ai_key:
        prompt = ("Визнач одну тему запитання. Поверни тільки англійський ключ без пояснень. "
                  "Якщо запит не стосується цих тем, поверни unknown. " +
                  ", ".join(f"{k} = {v}" for k, v in TOPICS.items()) + "\n" + question.text)
        answer = engine._ask_ai(prompt, max_tokens=24)
        if isinstance(answer, str) and answer.strip() in TOPICS:
            return answer.strip(), True
    text = question.text.casefold()
    for key, pattern in (
        ("quotes", r"\bкп\b|пропозиц|комерційн"),
        ("undated", r"без (?:дат|дедлайн|термін|строк)|немає дат"),
        ("late", r"простроч|запізн|протермін|мину[вл]|зірван"),
        ("week", r"тиж|7 дн|сім дн|найближ"),
        ("priority", r"пріорит|термінов|важлив"),
        ("focus", r"уваг|почати|фокус|зведен|ризик|першу чергу"),
    ):
        if re.search(pattern, text):
            return key, False
    return None, False


def answer(question, engine, user):
    topic, ai = classify(question, engine)
    if not topic:
        return dict(title="Уточніть тему запитання", ai=False, count=0, items=[],
                    hint="Оберіть підказку про терміни, пріоритет або комерційні пропозиції.")
    today = date.today()
    day, week = today.isoformat(), (today + timedelta(days=6)).isoformat()
    with db.connect(snapshot_read=True) as c:
        c.execute("BEGIN")
        jobs = project_views.visible(c, user, board=True)
    rows = []
    for job in jobs.values():
        if job["stage"] == 5:
            continue
        due, expires = job["deadline"], job["expires"]
        reasons = {}
        if not due:
            reasons["undated"] = "Призначте дату виконання"
        elif due < day:
            reasons["late"] = f"Термін минув {due}. Уточніть стан робіт"
        elif due <= week:
            reasons["week"] = f"До {due}. Перевірте готовність"
        if job["stage"] < 3 and expires and expires <= week:
            reasons["quotes"] = (f"КП втратила чинність {expires}. Оновіть ціни" if expires < day
                                 else f"КП діє до {expires}. Уточніть рішення клієнта")
        if job["priority"] in ("high", "urgent"):
            reasons["priority"] = "Терміновий" if job["priority"] == "urgent" else "Високий пріоритет"
        keys = ("late", "quotes", "priority", "week") if topic == "focus" else (topic,)
        hits = [k for k in keys if k in reasons]
        if hits:
            first = hits[0]
            when = expires if first == "quotes" else due
            rank = (keys.index(first), job["priority"] != "urgent" if first == "priority" else False,
                    when or "9999", job["id"])
            rows.append((rank, dict(id=job["id"], name=job["name"],
                                    reason=" · ".join(reasons[k] for k in hits))))
    rows.sort(key=lambda pair: pair[0])
    return dict(title=TOPICS[topic], ai=ai, count=len(rows), items=[item for _, item in rows[:12]],
                hint=f"Станом на {day}. Враховано доступні незавершені проєкти поза архівом.")
