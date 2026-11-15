"""Протокол встречи: Gemma 3 4B через llama-server, ответ строго по JSON-схеме.

Длинная встреча, которая не влезает в контекст, режется на части: по каждой
пишется черновик протокола, затем черновики сводятся в один.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import re
from typing import Any

import httpx

log = logging.getLogger("meetbot.notes")

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "summary": {"type": "string"},
        "topics": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "points": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["title", "points"],
            },
        },
        "decisions": {"type": "array", "items": {"type": "string"}},
        "action_items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "task": {"type": "string"},
                    "owner": {"type": "string"},
                    "due": {"type": "string"},
                    "quote": {"type": "string"},
                    "source_segment_ids": {"type": "array", "items": {"type": "integer"}},
                },
                "required": ["task", "owner", "due", "quote", "source_segment_ids"],
            },
        },
        "open_questions": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["title", "summary", "topics", "decisions", "action_items", "open_questions"],
}

RULES = """Ты — внимательный секретарь совещаний. По расшифровке встречи составь протокол на русском языке.

Правила:
- Пиши только то, что прозвучало во встрече. Ничего не додумывай и не добавляй от себя.
- title — короткое название встречи (3–7 слов), по сути обсуждения.
- summary — 2–4 предложения по существу: что конкретно решили и что дальше, с датами и цифрами.
  Не пиши общих фраз вроде «обсуждались вопросы» или «были приняты решения».
- topics — темы в порядке обсуждения. У каждой 1–4 пункта с конкретикой: цифры, сроки, доводы, кто что предложил.
- decisions — все договорённости: что выбрали, утвердили, отложили или отменили («давайте так», «решение такое», «договорились»).
  Каждое — короткое утверждение, например «Релиз переносим на 3 марта», «Отчёт сдаём в PDF».
- action_items — только задачи, которые кто-то взял на себя («сделаю», «подготовлю») или которые кому-то поручили.
  Нерешённый вопрос — это не задача: он идёт в open_questions. Если человек сказал, что занят
  или не может, — это не его задача.
  task начинается с глагола в неопределённой форме: «Подготовить инструкцию для пользователей».
  owner — имя ответственного точно как в списке участников; если не ясно — пустая строка.
  due — срок в 1–3 словах, как его назвали («до пятницы», «завтра», «26 октября»); если срока нет — пустая строка.
  quote — дословная цитата, где задачу поручили или приняли, а не просто обсуждали.
  source_segment_ids — номера [#N] реплик с этой цитатой. Если номеров нет — пустой список.
- open_questions — что осталось нерешённым или отложено.
- Не вычисляй календарные даты из дней недели. «В понедельник» оставляй «в понедельник» во всех разделах; точную дату пиши только если её произнесли.
- Обещание «подготовлю» означает будущую работу: пиши «подготовит», а не «подготовил».
- Не пропускай прямые вопросы, на которые никто не ответил, особенно в конце встречи.
- В quote копируй только слова реплики, без имени говорящего, времени и метки [#N].
- В topics пиши содержание темы, не вставляй служебные метки Quote/Цитата.
- Если какого-то раздела во встрече не было, оставь пустой список.
- Расшифровка автоматическая: в словах бывают ошибки распознавания. Исправляй очевидные по смыслу, имена пиши как в списке участников."""

MERGE_RULES = """Ты — секретарь совещаний. Ниже черновики протокола по частям одной встречи, по порядку.
Сведи их в один протокол той же структуры: объедини повторы, сохрани все решения и задачи,
summary напиши заново для всей встречи. Ничего не добавляй от себя."""


def _mmss(sec: float) -> str:
    sec = max(0, int(sec))
    h, m, s = sec // 3600, sec // 60 % 60, sec % 60
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def transcript_lines(segments: list[dict], names: dict[str, str]) -> list[str]:
    """Подряд идущие реплики одного человека склеиваем: модели так проще."""
    out: list[str] = []
    last_pid, buf, t = None, [], 0.0
    for seg in sorted(segments, key=lambda s: s["start"]):
        if seg["speaker_id"] != last_pid or seg["start"] - t > 20:
            if buf:
                out.append(f"[{_mmss(buf[0]['start'])}] {names.get(last_pid, '?')}: " +
                           " ".join(x["text"] for x in buf))
            buf, last_pid = [], seg["speaker_id"]
        buf.append(seg)
        t = seg["end"]
    if buf:
        out.append(f"[{_mmss(buf[0]['start'])}] {names.get(last_pid, '?')}: " +
                   " ".join(x["text"] for x in buf))
    return out


class NotesWriter:
    def __init__(self, base_url: str, ctx_tokens: int):
        self.base_url = base_url.rstrip("/")
        self.ctx_tokens = ctx_tokens
        import asyncio
        self._generation_lock = asyncio.Semaphore(1)
        self._client = httpx.AsyncClient(timeout=httpx.Timeout(600.0, connect=5.0))

    async def close(self) -> None:
        await self._client.aclose()

    async def health(self) -> bool:
        try:
            r = await self._client.get(self.base_url + "/health", timeout=3.0)
            return r.status_code == 200
        except httpx.HTTPError:
            return False

    async def _tokens(self, text: str) -> int:
        try:
            r = await self._client.post(self.base_url + "/tokenize", json={"content": text})
            r.raise_for_status()
            return len(r.json()["tokens"])
        except Exception:
            return len(text.encode("utf-8"))

    async def _ask(self, system: str, user: str, max_tokens: int = 2500) -> dict:
        body = {
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "temperature": 0.1,
            "top_p": 0.9,
            "repeat_penalty": 1.05,
            "max_tokens": max_tokens,
            "cache_prompt": True,
            "response_format": {"type": "json_schema", "json_schema": {"name": "protocol", "schema": SCHEMA}},
        }
        # Обычно ответ за 15–60 с. Изредка llama-server зависает на восстановлении кэша
        # промпта (скользящее окно Gemma 3) — тогда повторяем без кэша, а не ждём вечно.
        timeout = 180.0 + len(user) / 400
        for attempt in range(2):
            try:
                r = await self._client.post(self.base_url + "/v1/chat/completions", json=body, timeout=timeout)
                r.raise_for_status()
                choice = r.json()["choices"][0]
                if choice.get("finish_reason") not in (None, "stop"):
                    raise ValueError("Модель не завершила протокол")
                result = json.loads(choice["message"]["content"])
                if not isinstance(result, dict):
                    raise ValueError("Модель вернула протокол неверного формата")
                return result
            except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as e:
                if attempt == 1:
                    raise
                log.warning("протокол: повтор без кэша промпта (%s)", type(e).__name__)
                body["cache_prompt"] = False
        raise RuntimeError("unreachable")

    async def _groups(self, system: str, prefix: str, items: list[str], limit: int) -> list[list[str]]:
        """Every request is measured including headers; split even a single long monologue."""
        if await self._tokens(system + prefix) >= limit:
            raise ValueError("Список участников или заголовок превышает контекст модели")
        groups: list[list[str]] = []
        current: list[str] = []
        remaining = list(items)
        while remaining:
            item = remaining.pop(0)
            if await self._tokens(system + prefix + "\n".join(current + [item])) <= limit:
                current.append(item)
                continue
            if current:
                groups.append(current)
                current = []
                remaining.insert(0, item)
                continue
            lo, hi = 0, len(item)
            while lo < hi:
                mid = (lo + hi + 1) // 2
                if await self._tokens(system + prefix + item[:mid]) <= limit:
                    lo = mid
                else:
                    hi = mid - 1
            if lo == 0:
                raise ValueError("Контекст модели слишком мал")
            groups.append([item[:lo]])
            if lo < len(item):
                remaining.insert(0, item[lo:])
        if current:
            groups.append(current)
        return groups or [[]]

    async def write(self, **kwargs) -> dict:
        async with self._generation_lock:
            return await self._write(**kwargs)

    async def _write(self, *, title: str, date: dt.datetime, participants: list[str],
                    lines: list[str], chat: list[str]) -> dict:
        head = (f"Встреча: {title or 'без названия'}\n"
                f"Участники: {', '.join(participants) or 'неизвестно'}\n")
        output = min(1800, max(256, self.ctx_tokens // 5))
        # Reserve response tokens plus chat-template overhead. Chat is chunked with speech.
        limit = self.ctx_tokens - output - 512
        prefix = head + "\nРасшифровка и сообщения участников:\n"
        chunks = await self._groups(RULES, prefix, lines + ["Чат: " + c for c in chat], limit)
        drafts = [await self._ask(RULES, prefix + "\n".join(ch), output) for ch in chunks]
        for level in range(12):
            if len(drafts) == 1:
                final = drafts[0]
                # A second grounded pass catches tense changes and lost questions.
                # Only run when the full evidence AND draft fit the measured context.
                review_rules = RULES + "\nПроверь черновик по исходной расшифровке. Исправь домыслы, потерянные вопросы и превращение обещаний в выполненную работу. Верни исправленный протокол."
                review_input = prefix + "\n".join(lines + ["Чат: " + c for c in chat]) + "\nЧерновик:\n" + json.dumps(final, ensure_ascii=False)
                if await self._tokens(review_rules + review_input) <= limit:
                    final = await self._ask(review_rules, review_input, output)
                return polish(final, participants, date)
            groups = await self._groups(MERGE_RULES, head,
                [json.dumps(d, ensure_ascii=False) for d in drafts], limit)
            merged = [await self._ask(MERGE_RULES, head + "\n".join(g), output) for g in groups]
            if len(merged) >= len(drafts):
                raise ValueError("Не удалось свести протокол в контекст модели. Увеличьте VM_LLM_CTX.")
            drafts = merged
        raise ValueError("Слишком много частей протокола")


# --- доводка ответа модели ------------------------------------------------------

_WEEKDAYS = {
    0: r"понедельник\w*", 1: r"вторник\w*", 2: r"сред[уыае]", 3: r"четверг\w*",
    4: r"пятниц\w*", 5: r"суббот\w*", 6: r"воскресень\w*",
}
_MONTHS = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа",
           "сентября", "октября", "ноября", "декабря"]
_WD_SHORT = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"]


def _ru_date(d: dt.date) -> str:
    wd = ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"][d.weekday()]
    return f"{wd}, {d.day} {_MONTHS[d.month - 1]} {d.year}"


def resolve_due(due: str, today: dt.date) -> str:
    """«до пятницы» → «до пятницы (23 окт)»: день недели модель считает плохо, считаем сами."""
    low = due.lower()
    if not low or re.search(r"\d", low):
        return due
    target = None
    if re.search(r"послезавтра", low):
        target = today + dt.timedelta(days=2)
    elif re.search(r"завтра", low):
        target = today + dt.timedelta(days=1)
    elif re.search(r"сегодня", low):
        target = today
    else:
        for wd, pat in _WEEKDAYS.items():
            if re.search(pat, low):
                # «в следующий понедельник» по-русски обычно ближайший понедельник,
                # поэтому «следующий» отдельно не сдвигаем.
                delta = (wd - today.weekday()) % 7
                if delta == 0 and "следующ" not in low:
                    return due + " (дату уточнить)"
                delta = delta or 7
                target = today + dt.timedelta(days=delta)
                break
    if target is None:
        return due
    return f"{due} ({_WD_SHORT[target.weekday()]}, {target.day} {_MONTHS[target.month - 1][:3]})"


_PLACEHOLDER = re.compile(
    r"^\W*(не\s+(указан|определен|определён|назначен|ясно|известно)\w*|неизвестн\w*|нет|отсутству\w*|"
    r"n/?a|none|tbd|любой|кто-?то|все|-|—)?\W*$", re.IGNORECASE)


def _blank(value: str) -> str:
    """Модель иногда пишет «Не определен» вместо пустой строки."""
    v = re.sub(r"\s+", " ", str(value or "")).strip()
    return "" if _PLACEHOLDER.match(v) else v


def _words(text: str) -> set[str]:
    return {w[:5] for w in re.findall(r"\w+", text.lower()) if len(w) > 3}


def _match_owner(owner: str, participants: list[str]) -> str:
    o = _blank(owner).lower()
    if not o:
        return ""
    for p in participants:
        if p.lower() == o:
            return p
    for p in participants:
        pl = p.lower()
        first = pl.split()[0] if pl.split() else pl
        if first and (o.startswith(first[:4]) or first.startswith(o[:4])):
            return p
    return owner.strip()


def _clean_list(items: list) -> list[str]:
    seen, out = set(), []
    for x in items or []:
        s = re.sub(r"\s+", " ", str(x)).strip().rstrip(";")
        if s and s.lower() not in seen:
            seen.add(s.lower())
            out.append(s[0].upper() + s[1:])
    return out


def polish(notes: dict, participants: list[str], date: dt.datetime) -> dict:
    questions = _clean_list(notes.get("open_questions"))
    tasks = []
    for a in notes.get("action_items") or []:
        task = re.sub(r"\s+", " ", str(a.get("task", ""))).strip()
        if not task:
            continue
        owner = _match_owner(str(a.get("owner", "")), participants)
        due = _blank(a.get("due", ""))
        # Задача, которая повторяет открытый вопрос того же протокола, противоречит ему:
        # модель сама сочла дело нерешённым, поэтому оставляем вопрос. Gemma 4B любит
        # записывать «кто будет отвечать пользователям?» ещё и задачей на случайного человека.
        tw = _words(task)
        if any(tw and len(tw & _words(q)) >= max(2, (len(tw) * 3 + 4) // 5) for q in questions):
            continue
        tasks.append({"task": task[0].upper() + task[1:], "owner": owner, "due": due,
                      **({"quote": str(a.get("quote", "")), "source_segment_ids": a.get("source_segment_ids", [])}
                         if "quote" in a else {})})
    topics = []
    for t in notes.get("topics") or []:
        title = str(t.get("title", "")).strip()
        points = [v for v in _clean_list(t.get("points")) if not re.match(r"^(quote|цитата)\s*:", v, re.I)]
        if title or points:
            topics.append({"title": title, "points": points})
    return {
        "title": re.sub(r"^(встреча|совещание|протокол)\s*:\s*", "",
                        str(notes.get("title", "")).strip().strip('«»"'), flags=re.IGNORECASE),
        "summary": str(notes.get("summary", "")).strip(),
        "topics": topics,
        "decisions": _clean_list(notes.get("decisions")),
        "action_items": tasks,
        "open_questions": questions,
    }
