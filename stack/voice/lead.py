"""The voice agent's sales call and the callback at the time a person named. Stdlib only (tested without Pipecat).

Sales call (campaigns.json `"kind": "sales"`, `/call lead`): the agent rings a person who asked about e-KNOT in the
chat, on behalf of e-KNOT. While it rings, bot.py reads from Chatwoot what the person said about themselves
(salesbot_profile), the next step code chose with the price for their house (salesbot_next), the offer
(salesbot_offer) and the last turns of the chat; context_text() puts them in the first turn of the call, so the agent
does not ask again what is known and names only the price code computed.

Callback: save_outcome takes callback_at, the time the person named as «YYYY-MM-DD HH:MM» in Astana (the first turn
tells the model the current time). callback_epoch() accepts it only from 5 minutes to 14 days ahead. bot.py
GET /callbacks lists the due ones; group-watcher places them through the same /call checks (watcher.py callbacks_tick).
"""
import re
from datetime import datetime, timedelta, timezone

ASTANA = timezone(timedelta(hours=5))
WEEKDAYS = ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"]
MIN_AHEAD, MAX_AHEAD = 5 * 60, 14 * 86400
DUE_WINDOW = 2 * 3600  # a callback missed by more than this (quiet hours, busy lines) goes to the operator instead


def now_line(now):
    t = datetime.fromtimestamp(now, ASTANA)
    return f"Сейчас {WEEKDAYS[t.weekday()]}, {t:%Y-%m-%d %H:%M} по Астане."


def callback_epoch(value, now):
    """«2026-12-02 15:00» (Astana) -> epoch seconds, or None when it is not a time from 5 min to 14 days ahead."""
    m = re.match(r"^\s*(\d{4}-\d{2}-\d{2})[ T](\d{1,2}):(\d{2})", str(value or ""))
    if not m:
        return None
    try:
        t = datetime.strptime(f"{m.group(1)} {int(m.group(2)):02d}:{m.group(3)}", "%Y-%m-%d %H:%M").replace(tzinfo=ASTANA)
    except ValueError:
        return None
    at = t.timestamp()
    return at if MIN_AHEAD <= at - now <= MAX_AHEAD else None


def due(rows, now):
    """rows: (outcome_id, call_id, peer, campaign, callback, callback_at, conv, later_call) -> the due callbacks.
    later_call: another call to this person in the campaign started after this one (the callback already happened
    or the operator called again)."""
    out = []
    for oid, call_id, peer, campaign, callback, at, conv, later in rows:
        if at and at <= now < at + DUE_WINDOW and not later:
            out.append({"outcome_id": oid, "call_id": call_id, "peer": peer, "campaign": campaign,
                        "callback": callback, "callback_at": at, "conversation_id": conv})
    return out


def context_text(name, profile, next_step, offer, turns, now):
    """The first turn of a sales call: the person picked up, the current time, what is known from the chat."""
    parts = ["(человек взял трубку)", now_line(now)]
    if name:
        parts.append(f"Имя в контакте: {name}.")
    if profile:
        parts.append(f"Сам сказал о себе в переписке: {profile}")
    if offer:
        parts.append(f"С чего начался разговор (предложение в переписке): {offer[:400]}")
    if next_step:
        parts.append(f"Следующий шаг продажи (выбран системой, расчёт для его дома бери только отсюда): {next_step[:800]}")
    if turns:
        parts.append("Последние сообщения переписки:\n" + "\n".join(f"{w}: {t[:300]}" for w, t in turns[-10:]))
    else:
        parts.append("Переписки с ним нет: спроси, кто он для дома и что его интересует.")
    return "\n".join(parts)


def chat_turns(messages):
    """Chatwoot messages (oldest first) -> [(who, text)]: public text only, no private notes or activity."""
    out = []
    for m in messages:
        text = (m.get("content") or "").strip()
        if m.get("private") or m.get("message_type") not in (0, 1) or not text:
            continue
        out.append(("Человек" if m["message_type"] == 0 else "e-KNOT", text))
    return out
