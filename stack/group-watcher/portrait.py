"""A resident's portrait and their rating as a buyer, for the operator (never for the seller bot, never sent to
the person).

Portrait (LLM, PORTRAIT_MODEL): who the person is in the house chats as their own messages show it. Their role as a
guess with the evidence; what they write about (topics with counts); how they relate to the management (stance);
what they do in the chat (ask, complain, help, organize, inform); how they write (short or detailed, formal or not,
Russian or Kazakh); which e-KNOT services fit what they wrote; how to talk to them; a summary. It is built from the
previous portrait plus what is new (group messages, the person's lines in private chats, the facts they stated,
the needs found), so it keeps what it learned after old messages are pruned.

What the portrait never holds, by the prompt and by the schema (no free field for it): health, religion,
ethnicity, politics, family, income, age, gender, any diagnosis or psychological label. «Psychological» here means
communication style and motivation in the chat only. Consent for profiling residents is the mentor's decision:
PORTRAIT=testers (default) builds portraits of testers only; all = everyone in watched groups; off.

Rating 0–100 (rating()), computed in code, every point with its reason, so an operator can see why and a later
report can calibrate it against outcomes:
    role the person stated:  chairman 35, management company 30, council 25, owner 10, tenant/resident 0
    role only guessed from the chat: half of that
    needs found in groups: 8 each, up to 24; one in the last 14 days +6
    services the portrait says fit: 4 each, up to 8
    replied in a private chat to our offer: +15
    house and apartment count stated: +5 each; a decision maker with them (QUALIFIED): +10
    organizes others in the chat: +5;  conflict with the management: -5
    opted out («стоп»): 0, nothing else counts
Tier: 60+ hot, 30–59 warm, below 30 cold.

Stdlib only. watcher.py owns the database, HTTP and Chatwoot and passes them in.
"""
import json, os, time

MODE = os.environ.get("PORTRAIT", "testers")  # off | testers | all
MODEL = os.environ.get("PORTRAIT_MODEL", "")  # empty: the watcher's model
EVERY = float(os.environ.get("PORTRAIT_EVERY_SECONDS", "3600"))  # how often due portraits are looked for
PER_RUN = int(os.environ.get("PORTRAIT_PER_RUN", "5"))  # model calls per run (cost)
MIN_HOURS = float(os.environ.get("PORTRAIT_MIN_HOURS", "6"))  # one person is not re-read more often
MIN_MESSAGES = int(os.environ.get("PORTRAIT_MIN_MESSAGES", "2"))  # group messages before a first portrait

SCHEMA = """
CREATE TABLE IF NOT EXISTS portraits (contact_id INTEGER PRIMARY KEY, data TEXT NOT NULL, score INTEGER NOT NULL,
  tier TEXT NOT NULL, why TEXT NOT NULL, seen_msg INTEGER NOT NULL, updated_at REAL NOT NULL);
"""

ROLES = {"CHAIRMAN": "председатель ОСИ", "COUNCIL": "член совета дома", "UK": "управляющая компания",
         "OWNER": "собственник", "TENANT": "арендатор", "RESIDENT": "жилец", "UNKNOWN": "не понятно"}
ROLE_POINTS = {"CHAIRMAN": 35, "UK": 30, "COUNCIL": 25, "OWNER": 10, "TENANT": 0, "RESIDENT": 0, "UNKNOWN": 0}
DECIDERS = {"CHAIRMAN", "COUNCIL", "UK"}
TOPICS = {"leak": "протечки, вода", "heating": "отопление", "elevator": "лифт", "cleaning": "уборка, мусор",
          "electricity": "электричество", "repair": "ремонт, капремонт", "yard": "двор, парковка",
          "noise": "шум, соседи", "security": "безопасность, домофон", "fees": "взносы, оплата, тарифы",
          "meeting": "собрания, голосование", "management": "работа ОСИ, УК, председателя",
          "documents": "документы, отчёты", "other": "другое"}
STANCES = {"CONSTRUCTIVE": "конструктивный", "NEUTRAL": "нейтральный", "CRITICAL": "критикует управление",
           "CONFLICT": "в конфликте с управлением"}
ACTIVITY = {"ASKS": "спрашивает", "COMPLAINS": "жалуется", "HELPS": "помогает соседям", "ORGANIZES": "организует",
            "INFORMS": "сообщает новости"}
TIERS = {"HOT": "горячий", "WARM": "тёплый", "COLD": "холодный"}

PROMPT = """Ты помогаешь менеджеру e-KNOT (сервисы для ОСИ и жильцов многоквартирных домов в Казахстане) понять
человека из чатов дома, чтобы говорить с ним по делу. Составь портрет только по его сообщениям ниже.

Правила:
- Только то, что видно из сообщений. Не угадывай и не упоминай здоровье, религию, национальность, политику,
  семью, доходы, возраст, пол; никаких диагнозов и психологических ярлыков. Портрет описывает, о чём и как
  человек пишет в чате дома, не его личность.
- Есть прежний портрет: сохрани то, что новые сообщения не опровергают, и добавь новое. Счётчики тем считаются
  только по сообщениям в чатах дома: прежние плюс новые. Сообщения из лички показаны для понимания, в счётчики
  не входят (их могли видеть и в прошлый раз).
- role_guess: роль в доме по его словам или поведению; role_evidence: короткая цитата или причина; UNKNOWN, если
  не видно.
- interests: только услуги из списка, которые подходят тому, о чём он писал; why: в чём связь, одной фразой.
- approach: как с ним говорить, 1–2 предложения (например: коротко и цифрами, без давления; начать с его
  проблемы с лифтом).
- summary: 2–3 предложения для менеджера: кто он в доме, что его волнует, есть ли повод предложить услугу.

Услуги e-KNOT:
{catalog}"""


def llm_schema(service_ids):
    s = lambda **kw: {"type": "string", **kw}
    return {"type": "object", "required": ["role_guess", "role_evidence", "topics", "stance", "activity", "style",
                                           "interests", "approach", "summary"],
            "properties": {
        "role_guess": s(enum=list(ROLES)), "role_evidence": s(),
        "topics": {"type": "array", "items": {"type": "object", "required": ["topic", "count"],
                   "properties": {"topic": s(enum=list(TOPICS)), "count": {"type": "integer"}}}},
        "stance": s(enum=list(STANCES)),
        "activity": {"type": "array", "items": s(enum=list(ACTIVITY))},
        "style": {"type": "object", "required": ["length", "formal", "language"],
                  "properties": {"length": s(enum=["SHORT", "DETAILED"]), "formal": {"type": "boolean"},
                                 "language": s(enum=["ru", "kk", "mixed"])}},
        "interests": {"type": "array", "items": {"type": "object", "required": ["service", "why"],
                      "properties": {"service": s(enum=list(service_ids)), "why": s()}}},
        "approach": s(), "summary": s(),
    }}


def normalize(p, service_ids):
    """Drop what the schema does not allow, clamp the counts; the model's JSON is not trusted as is."""
    p = dict(p or {})
    if p.get("role_guess") not in ROLES:
        p["role_guess"] = "UNKNOWN"
    topics = {}
    for t in p.get("topics") or []:
        if isinstance(t, dict) and t.get("topic") in TOPICS:
            try:
                n = max(1, min(999, int(t.get("count") or 1)))
            except (TypeError, ValueError):
                n = 1
            topics[t["topic"]] = max(n, topics.get(t["topic"], 0))
    p["topics"] = [{"topic": k, "count": v} for k, v in sorted(topics.items(), key=lambda kv: -kv[1])][:8]
    if p.get("stance") not in STANCES:
        p["stance"] = "NEUTRAL"
    p["activity"] = [a for a in dict.fromkeys(p.get("activity") or []) if a in ACTIVITY]
    seen, interests = set(), []
    for i in p.get("interests") or []:
        if isinstance(i, dict) and i.get("service") in service_ids and i["service"] not in seen:
            seen.add(i["service"])
            interests.append({"service": i["service"], "why": str(i.get("why") or "")[:200]})
    p["interests"] = interests[:4]
    st = p.get("style") if isinstance(p.get("style"), dict) else {}
    p["style"] = {"length": st.get("length") if st.get("length") in ("SHORT", "DETAILED") else "SHORT",
                  "formal": bool(st.get("formal")),
                  "language": st.get("language") if st.get("language") in ("ru", "kk", "mixed") else "ru"}
    for k, n in (("role_evidence", 200), ("approach", 300), ("summary", 600)):
        p[k] = str(p.get(k) or "")[:n]
    return p


def rating(sig):
    """(score 0–100, tier, [(points, reason)]) from the signals (see the module docstring).
    sig: opted_out, stated_role, guessed_role, needs (count), recent_need, interests (count), replied, house,
    apartments, organizes, conflict."""
    if sig.get("opted_out"):
        return 0, "COLD", [(0, "отказался от сообщений («стоп»)")]
    why = []
    role = sig.get("stated_role")
    if role in ROLE_POINTS and ROLE_POINTS[role]:
        why.append((ROLE_POINTS[role], f"{ROLES[role]} (сам сказал)"))
    elif not role and ROLE_POINTS.get(sig.get("guessed_role"), 0):
        why.append((ROLE_POINTS[sig["guessed_role"]] // 2, f"похоже, {ROLES[sig['guessed_role']]} (по чату)"))
    if sig.get("needs"):
        why.append((min(24, 8 * sig["needs"]), f"потребностей в группах: {sig['needs']}"))
        if sig.get("recent_need"):
            why.append((6, "потребность за последние 14 дней"))
    if sig.get("interests"):
        why.append((min(8, 4 * sig["interests"]), f"подходящих услуг: {sig['interests']}"))
    if sig.get("replied"):
        why.append((15, "ответил в личке на предложение"))
    if sig.get("house"):
        why.append((5, "назвал дом"))
    if sig.get("apartments"):
        why.append((5, "назвал число квартир"))
    if role in DECIDERS and (sig.get("house") or sig.get("apartments")):
        why.append((10, "решает за дом и назвал его"))
    if sig.get("organizes"):
        why.append((5, "организует соседей в чате"))
    if sig.get("conflict"):
        why.append((-5, "в конфликте с управлением"))
    score = max(0, min(100, sum(p for p, _ in why)))
    return score, tier_of(score), why


def tier_of(score):
    return None if score is None else "HOT" if score >= 60 else "WARM" if score >= 30 else "COLD"


# What the dialog with us already shows (a reply, facts they gave us in private): the rating counts them, so a
# check of the rating against outcomes uses the score without them (prior), from what the groups alone show.
AFTER_CONTACT = ("replied", "house", "apartments")


def prior(sig):
    """The score from the groups alone: the role only as guessed in the chat, no reply, no stated facts."""
    s = dict(sig, stated_role=None, **{k: False for k in AFTER_CONTACT})
    return rating(s)[0]


def line(p, score, tier, why):
    """The short text for the Chatwoot contact attribute: what the operator sees next to the chat."""
    parts = [f"Рейтинг {score}/100 ({TIERS[tier]}): " + ", ".join(f"{r} {'+' if pts >= 0 else ''}{pts}"
                                                                  for pts, r in why)]
    topics = [t for t in p.get("topics") or [] if t["topic"] != "other"]  # «другое» tells the operator nothing
    if topics:
        parts.append("Темы: " + ", ".join(f"{TOPICS[t['topic']]} {t['count']}" for t in topics[:4]))
    if p.get("approach"):
        parts.append("Подход: " + p["approach"])
    return " · ".join(parts)[:900]


def markdown(p, score, tier, why, catalog):
    names = {s["id"]: s["name"] for s in catalog}
    st = p["style"]
    lines = [f"**Рейтинг покупателя:** {score} из 100, {TIERS[tier]}",
             "**Из чего:** " + "; ".join(f"{r} ({'+' if pts >= 0 else ''}{pts})" for pts, r in why),
             f"**Кратко:** {p.get('summary', '')}",
             f"**Роль (по чату):** {ROLES[p['role_guess']]}" + (f", «{p['role_evidence']}»" if p.get("role_evidence")
                                                                 else ""),
             "**Темы:** " + (", ".join(f"{TOPICS[t['topic']]} ({t['count']})" for t in p["topics"]) or "нет"),
             f"**Отношение к управлению:** {STANCES[p['stance']]}",
             "**В чате:** " + (", ".join(ACTIVITY[a] for a in p["activity"]) or "мало пишет"),
             f"**Как пишет:** {'коротко' if st['length'] == 'SHORT' else 'подробно'}, "
             f"{'официально' if st['formal'] else 'неформально'}, "
             f"{ {'ru': 'по-русски', 'kk': 'по-казахски', 'mixed': 'по-русски и по-казахски'}[st['language']] }",
             "**Подходящие услуги:** " + ("; ".join(f"{names.get(i['service'], i['service'])}: {i['why']}"
                                                   for i in p["interests"]) or "пока нет"),
             f"**Как говорить:** {p.get('approach', '')}",
             "\n_Портрет по сообщениям в чатах дома и в личке (group-watcher/portrait.py). Только для менеджера._"]
    return "\n\n".join(lines)


def build_input(prev, messages, dm_lines, facts, needs):
    """The user message for the model: the previous portrait and what is new, numbered by source."""
    out = []
    if prev:
        keep = {k: prev.get(k) for k in ("role_guess", "role_evidence", "topics", "stance", "activity", "style",
                                         "interests", "approach", "summary")}
        out.append("Прежний портрет (JSON):\n" + json.dumps(keep, ensure_ascii=False))
    if messages:
        out.append("Новые сообщения в чатах дома:\n" + "\n".join(
            f"- [{time.strftime('%d.%m', time.gmtime(m['created_at']))}, {m.get('group_name') or 'группа'}] "
            f"{m['text'][:500]}" for m in messages))
    if dm_lines:
        out.append("Его последние сообщения в личке с помощником e-KNOT (для понимания, в счётчики тем не входят):\n" + "\n".join(f"- {t[:400]}" for t in dm_lines))
    if facts:
        out.append("Что он сам сказал о себе (проверено): " + facts)
    if needs:
        out.append("Найденные потребности: " + "; ".join(f"{n['service']}: «{(n.get('quote') or '')[:200]}»"
                                                        for n in needs))
    return "\n\n".join(out)
