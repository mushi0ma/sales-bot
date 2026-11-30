"""Hints for the operator: what to write to this resident now, why, what to avoid, the next step. Built from the
resident's portrait (portrait.py), what they said about themselves, the next step code chose (dialog/policy.py, with
the price for their house) and the last turns of the chat. The draft reply passes the same code check as the
seller's replies (dialog/check.py guard: no invented sum, no promised time, no guarantee); what was cut is said.

When (watcher.py):
  handoff   the seller handed the chat to a manager: a note in that chat and a message to the operator's own chat
  /hint     an operator's private note in a chat: a note there, on demand
  hot       a resident's rating became hot (60+): a message to the operator's own chat, with what to offer
The operator's own chats (GW_OPERATOR_CONVERSATIONS: Chatwoot conversation ids of the operator writing to the bot's
WhatsApp or Telegram from their own phone) carry the messages to the operator's phone; the seller stays out of them
(our message there makes it step aside), and group-watcher reads nothing in them.

Stdlib only. watcher.py owns the database, HTTP and Chatwoot and passes them in.
"""
import json, os, re, time

MODE = os.environ.get("HINTS", "testers")  # off | testers | all (residents' hints: the portrait's consent question)
MODEL = os.environ.get("HINT_MODEL", "gemini-3.8-flash")
OPERATOR_CONVS = [int(c) for c in re.findall(r"\d+", os.environ.get("OPERATOR_CONVERSATIONS", ""))]
HOT = 60
REPEAT_SECONDS = 600  # one hint per chat and trigger in this window (the seller may write several notes)

PROMPT = """Ты опытный менеджер по продажам e-KNOT (сервисы для ОСИ и жильцов многоквартирных домов в Казахстане)
и подсказываешь коллеге-оператору, что написать этому человеку сейчас.

Правила для черновика (say):
- 1–3 коротких предложения, на «вы», на языке человека (русский или казахский), как пишет живой менеджер
  в мессенджере: без разметки, списков и канцелярита.
- Только факты из услуг ниже и из «Следующего шага» (там расчёт для его дома). Не обещай сроки и результат,
  не придумывай цены и скидки. Не упоминай портрет, рейтинг и то, что ты знаешь о нём из чатов дома.
- Опирайся на его ситуацию и вопрос: ответь на него, затем предложи один конкретный шаг.
- Пишет сам менеджер-человек от своего имени: не «коллега подключится», не «передам менеджеру», он и есть менеджер.
why: почему именно так (1–2 предложения, со ссылкой на его слова или портрет). avoid: чего с ним не делать
(одна фраза). next_step: что менеджеру сделать после ответа (созвониться, отправить договор, назначить демо);
«Следующий шаг продажи» написан для бота-продавца: его служебные слова (метки, handoff_to_human, заметки) не повторяй.

Услуги e-KNOT:
{catalog}"""

SCHEMA = {"type": "object", "required": ["say", "why", "avoid", "next_step"],
          "properties": {k: {"type": "string"} for k in ("say", "why", "avoid", "next_step")}}

TRIGGERS = {"handoff": "Продавец передал диалог менеджеру", "ask": "Оператор попросил подсказку",
            "hot": "Жилец стал горячим покупателем"}


def build_input(trigger, who, portrait_line, facts, next_step, turns, extra=""):
    parts = [f"Повод: {TRIGGERS[trigger]}." + (f" {extra}" if extra else ""), f"Человек: {who or 'имя неизвестно'}."]
    if facts:
        parts.append(f"Сам сказал о себе: {facts}")
    if portrait_line:
        parts.append(f"Портрет (только для тебя): {portrait_line}")
    if next_step:
        parts.append(f"Следующий шаг продажи (выбран кодом): {next_step}")
    if turns:
        parts.append("Последние сообщения переписки:\n" + "\n".join(f"{w}: {t[:500]}" for w, t in turns[-12:]))
    else:
        parts.append("Переписки с ним ещё нет: черновик — первое сообщение от менеджера e-KNOT.")
    return "\n\n".join(parts)


def normalize(h):
    h = h if isinstance(h, dict) else {}
    return {k: re.sub(r"\s+", " ", str(h.get(k) or "")).strip()[:600] for k in ("say", "why", "avoid", "next_step")}


def checked(hint, guard, sums, person_text, stage):
    """The draft through the seller's code check; (hint, what was cut)."""
    decision, text, issues = guard(hint["say"], sums, person_text, stage)
    return dict(hint, say=text), [w for _, w in issues] if decision == "replace" else []


def note_text(hint, trigger, score=None, tier_label=None, cut=()):
    head = f"💡 Подсказка оператору ({TRIGGERS[trigger].lower()})"
    if score is not None:
        head += f", рейтинг {score}/100 ({tier_label})"
    lines = [head + ":", f"Написать: {hint['say']}", f"Почему: {hint['why']}", f"Не делать: {hint['avoid']}",
             f"Дальше: {hint['next_step']}"]
    if cut:
        lines.append("Из черновика убрано проверкой: " + "; ".join(f"«{w}»" for w in cut))
    return "\n".join(lines)


def dm_text(hint, trigger, who, link, score=None, tier_label=None):
    """The message to the operator's own chat: plain text, the link first so it opens the chat in one tap."""
    head = f"{TRIGGERS[trigger]}: {who or 'жилец'}" + (f", рейтинг {score}/100 ({tier_label})" if score is not None
                                                      else "")
    return "\n".join([head, link or "", f"Написать: {hint['say']}", f"Почему: {hint['why']}",
                      f"Дальше: {hint['next_step']}"]).replace("\n\n", "\n")


class Throttle:
    def __init__(self, seconds=REPEAT_SECONDS):
        self.seconds, self.seen = seconds, {}

    def ok(self, key, now=None):
        now = now or time.time()
        if now - self.seen.get(key, 0) < self.seconds:
            return False
        self.seen[key] = now
        return True


def parse(raw):
    return normalize(json.loads(raw or "{}"))
