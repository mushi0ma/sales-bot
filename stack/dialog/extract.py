"""Level 1 of the dialog core: what the person has said about themselves, as code-checked facts.

From the person's new messages of a private dialog (chat now, the voice call later) one model call extracts three
facts the sale depends on: their role for the house, the house, the number of apartments in it. The model only
proposes; code accepts a fact only with a verbatim quote from the person's NEW message that really supports it:
    role        a role word in the quote, not negated («я не председатель») and not someone else's («наш
                председатель»), or a short «да» right after the assistant asked about exactly that one role;
    house       every word and number of the value is in the quote (no invented city or street), the value is not a city
                alone, and the quote names a house (a number, дом, ул., ЖК, үй, көше) or answers the question about it;
    apartments  the number is in the quote, as digits or words («около ста двадцати», «жүз жиырма»), next to
                «квартир/пәтер» or answering a question about them, and it is not the person's own flat («живу в 45
                квартире»).
A newer accepted value replaces the older one: the person corrected themselves (57 → 228).

Stdlib only, no I/O: the caller passes the dialog and a function that calls the model. Used by group-watcher
(watcher.py, the seller's private chats); the next levels (stage machine, next step, checked reply) build on it.

    turns = from_chatwoot(messages)                   # Chatwoot /conversations/{id}/messages payload
    if worth_asking(turns, since_id):
        profile, changed = extract(turns, since_id, known_profile, call)   # call(system, user, schema) -> JSON text
"""
import json, re

ROLES = ("CHAIRMAN", "COUNCIL", "UK", "OWNER", "TENANT", "RESIDENT")
ROLE_LABEL = {"CHAIRMAN": "председатель ОСИ", "COUNCIL": "член совета дома", "UK": "управляющая компания",
              "OWNER": "собственник", "TENANT": "арендатор", "RESIDENT": "жилец"}
FIELDS = ("role", "house", "apartments")
CONTEXT_TURNS = 10
MAX_APARTMENTS = 5000

_W = r"[а-яёәғқңөұүһіa-z]"  # a letter: roots below must not start inside a longer word («посоветуйте»)
ROLE_RE = {
    "CHAIRMAN": rf"(?<!{_W})(председат|төраға|торага)",
    "COUNCIL": rf"(?<!{_W})(совет(?!у)|кеңес|кенес)",
    "UK": rf"(?<!{_W})(управляющ|ук(?!{_W})|кск(?!{_W})|басқарушы|басқару компания)",
    "OWNER": rf"(?<!{_W})(собственни|хозя(ин|йка) квартир|меншік иесі|пәтер иесі|пәтердің иесі|үй иесі)",
    "TENANT": rf"(?<!{_W})(аренд|снима(ю|ем) квартир|съ[её]мн|жалға)",
    "RESIDENT": rf"(?<!{_W})(жил(ец|ица|ьц)|жител|живу|тұрғын|турғын|тұрамын)",
}
ROLE_RE = {k: re.compile(v) for k, v in ROLE_RE.items()}
NEGATED_BEFORE = re.compile(rf"(?<!{_W})не\s+(являюсь\s+|был[аи]?\s+)?$")
NEGATED_AFTER = re.compile(r"^[а-яёәғқңөұүһі]*\s+емес")
SOMEONE_ELSES = re.compile(rf"(?<!{_W})(наш|наша|нашего|нашему|нашим|у нас|біздің|бiздiң)\s+(?:{_W}+\s+)?$")
YES = re.compile(r"^(да|ага|угу|верно|так точно|конечно|точно|иә|ия|иа|дұрыс|солай)(?!{w})".format(w=_W))
APT_RE = re.compile(rf"(?<!{_W})(квартир|кв(?!{_W})|кв\.|пәтер|патер)")
OWN_FLAT_RE = r"((квартир[аеуы]|кв\.?)\s*№?\s*{n}(?!\d)|(?<!\d){n}\s*-?\s*(я|й|ой|ей|ая)?\s*квартир[аеу](?!{w})|(?<!\d){n}\s*-?\s*пәтерде)"
HOUSE_RE = re.compile(rf"(?<!{_W})(дом|д\.|ул\.|ул(?!{_W})|улиц|проспект|пр\.|мкр|микрорайон|жк(?!{_W})|жилой комплекс|"
                      rf"корпус|блок|адрес|үй|көше|даңғыл|шағын аудан|кешен)")
DIGIT_RE = re.compile(r"\d")
# A city is where the house is, not the house: «у нас 4 дома в Алматы» names no house.
CITIES = ("астана", "нур-султан", "нурсултан", "алматы", "алма-ата", "шымкент", "караганд", "қарағанд", "актобе",
          "ақтөбе", "тараз", "павлодар", "усть-каменогорск", "өскемен", "оскемен", "семей", "атырау", "костанай",
          "қостанай", "кызылорд", "қызылорд", "уральск", "орал", "петропавловск", "петропавл", "актау", "ақтау",
          "темиртау", "туркестан", "түркістан", "кокшетау", "көкшетау", "талдыкорган", "талдықорған", "экибастуз",
          "екібастұз", "жезказган", "жезқазған", "балхаш", "балқаш", "конаев", "қонаев", "рудный", "город", "г",
          "қала", "в", "из")


def norm(s):
    s = (s or "").casefold().replace("ё", "е")
    s = re.sub(r"\s+", " ", s)
    return s.strip().strip("«»\"'“”„").strip()


# ---------------------------------------------------------------- the dialog

def message_text(m):
    """What a Chatwoot message says: its text and the transcription of a voice note (agents writes it into the
    attachment's meta a few seconds after the message arrives)."""
    heard = [(a.get("meta") or {}).get("transcribed_text") or "" for a in m.get("attachments") or []]
    return " ".join(t.strip() for t in [m.get("content") or "", *heard] if t and t.strip())


def unheard_audio(messages, since_id):
    """A person's voice note after since_id that is not transcribed yet: the read waits for it."""
    return any(m.get("message_type") == 0 and (m.get("id") or 0) > since_id and not m.get("private")
               and any(a.get("file_type") == "audio" and not (a.get("meta") or {}).get("transcribed_text")
                       for a in m.get("attachments") or [])
               for m in messages or [])


def from_chatwoot(messages):
    """Chatwoot messages (any order) -> [{"id", "who": "person"|"assistant", "text"}], oldest first. Private notes and
    activity lines are left out; operators' public messages count as the assistant side (their questions too).
    A voice note counts with its transcription."""
    out = []
    for m in sorted(messages or [], key=lambda m: m.get("id") or 0):
        text = message_text(m)
        if not text or m.get("private") or m.get("message_type") not in (0, 1, 3):
            continue
        out.append({"id": m["id"], "who": "person" if m["message_type"] == 0 else "assistant", "text": text[:1500]})
    return out


def new_person_turns(turns, since_id):
    return [t for t in turns if t["who"] == "person" and t["id"] > since_id]


def asked_before(turns, turn_id):
    """The assistant's last message before the person's message turn_id ("" if none)."""
    prev = ""
    for t in turns:
        if t["id"] >= turn_id:
            break
        if t["who"] == "assistant":
            prev = t["text"]
        else:
            prev = ""  # the person spoke in between: the question is no longer what this message answers
    return norm(prev)


def worth_asking(turns, since_id):
    """Cheap gate before the model: a new message of the person mentions a role, a house, apartments or a number,
    or answers the assistant's question about one of them («Да», «Абая 10»)."""
    for t in new_person_turns(turns, since_id):
        text = norm(t["text"])
        if (DIGIT_RE.search(text) or APT_RE.search(text) or HOUSE_RE.search(text) or number_words(text)
                or any(r.search(text) for r in ROLE_RE.values())):
            return True
        q = asked_before(turns, t["id"])
        if q and (APT_RE.search(q) or HOUSE_RE.search(q) or any(r.search(q) for r in ROLE_RE.values())):
            return True
    return False


# ---------------------------------------------------------------- the model

SCHEMA = {"type": "object", "required": ["role", "role_quote", "house", "house_quote", "apartments",
                                         "apartments_quote"],
          "properties": {"role": {"type": "string", "enum": [""] + list(ROLES)}, "role_quote": {"type": "string"},
                         "house": {"type": "string"}, "house_quote": {"type": "string"},
                         "apartments": {"type": "integer"}, "apartments_quote": {"type": "string"}}}


def summary(profile):
    """One line for people and prompts: «Роль: председатель ОСИ; дом: Абая 10, Астана; квартир: 120» ("" if empty)."""
    parts = []
    if (profile.get("role") or {}).get("value"):
        parts.append("роль: " + ROLE_LABEL.get(profile["role"]["value"], profile["role"]["value"]))
    if (profile.get("house") or {}).get("value"):
        parts.append("дом: " + profile["house"]["value"])
    if (profile.get("apartments") or {}).get("value"):
        parts.append(f"квартир: {profile['apartments']['value']}")
    s = "; ".join(parts)
    return s[:1].upper() + s[1:]


def build_prompt(turns, since_id, known):
    system = (
        "Ты читаешь личную переписку помощника e-KNOT (сервисы для ОСИ и жильцов многоквартирных домов в Казахстане) "
        "с человеком, на русском или казахском. Найди в сообщениях человека с пометкой NEW, что он САМ сказал о себе:\n"
        "- role: кто он для дома. CHAIRMAN — председатель ОСИ (төраға); COUNCIL — член совета дома (үй кеңесі); "
        "UK — управляющая компания, КСК, басқарушы компания; OWNER — собственник квартиры (пәтер иесі); TENANT — "
        "снимает квартиру (жалға алушы); RESIDENT — жилец, житель или «живу в этом доме», не уточнил, собственник ли (тұрғын, тұрамын).\n"
        "- house: его дом: город, улица и номер или название ЖК, словами человека, без своих дополнений. Один город без улицы, номера или ЖК — не house.\n"
        "- apartments: сколько всего квартир в его доме, целое число; число словами тоже («около ста» — 100, «жүз жиырма» — 120).\n"
        "Правила:\n"
        "- Только сказанное в NEW сообщениях человека. Сообщения помощника и старые сообщения — лишь контекст: "
        "короткое «да» или «иә» в ответ на вопрос помощника «вы председатель?» — это role, а сам вопрос — нет. Так же "
        "короткий ответ на вопрос помощника о доме («Кенесары 40» на «В каком доме вы живёте?») — это house, а на "
        "вопрос о квартирах («120») — apartments.\n"
        "- OWNER и TENANT — только если человек сам сказал, что он собственник или снимает; «живу в доме» — RESIDENT.\n"
        "- Про других людей не считается: «наш председатель не отвечает» не делает человека председателем.\n"
        "- Номер его собственной квартиры («живу в 45 квартире») — не число квартир в доме.\n"
        "- Дано то, что уже известно. Верни значение, только если оно новое или человек его исправил; иначе пусто "
        "(role \"\", house \"\", apartments 0).\n"
        "- Для каждого найденного значения *_quote — дословный отрывок NEW сообщения человека, где он это сказал, до "
        "120 символов. Для пустого значения quote пустой.")
    known_line = summary(known) or "ничего"
    window = turns[-CONTEXT_TURNS:]
    lines = [f"Уже известно: {known_line}", ""]
    for t in window:
        tag = "NEW " if t["who"] == "person" and t["id"] > since_id else ""
        lines.append(f"{tag}{'Человек' if t['who'] == 'person' else 'Помощник'}: {t['text']}")
    return system, "\n".join(lines)


# ---------------------------------------------------------------- code checks

def _find_turn(quote, turns, since_id):
    """The newest NEW message of the person that contains the quote, or None."""
    nq = norm(quote)
    if not nq:
        return None
    for t in reversed(new_person_turns(turns, since_id)):
        if nq in norm(t["text"]):
            return t
    return None


def role_supported(role, quote, asked):
    q = norm(quote)
    for m in ROLE_RE[role].finditer(q):
        before, after = q[:m.start()], q[m.end():]
        if NEGATED_BEFORE.search(before) or NEGATED_AFTER.match(after) or SOMEONE_ELSES.search(before):
            continue
        return True
    if YES.match(q) and len(q.split()) <= 3:
        asked_roles = [r for r, rx in ROLE_RE.items() if rx.search(asked)]
        return asked_roles == [role]
    return False


# Number words, ru (with the case forms people write: «около ста», «двухсот») and kk. Each word is a value and a
# magnitude: units and tens add, hundreds add, «тысяча/мың» multiplies what came before (or 1).
_NUM_WORDS = {}
for _v, _forms in (
        (0, "ноль нуль нөл"), (1, "один одна одно одного одной бір"), (2, "два две двух екі"),
        (3, "три трех трёх үш"), (4, "четыре четырех четырёх төрт"), (5, "пять пяти бес"), (6, "шесть шести алты"),
        (7, "семь семи жеті"), (8, "восемь восьми сегіз"), (9, "девять девяти тоғыз тогыз"),
        (10, "десять десяти"), (11, "одиннадцать одиннадцати"), (12, "двенадцать двенадцати"),
        (13, "тринадцать тринадцати"), (14, "четырнадцать четырнадцати"), (15, "пятнадцать пятнадцати"),
        (16, "шестнадцать шестнадцати"), (17, "семнадцать семнадцати"), (18, "восемнадцать восемнадцати"),
        (19, "девятнадцать девятнадцати"), (20, "двадцать двадцати жиырма"), (30, "тридцать тридцати отыз"),
        (40, "сорок сорока қырық кырык"), (50, "пятьдесят пятидесяти елу"), (60, "шестьдесят шестидесяти алпыс"),
        (70, "семьдесят семидесяти жетпіс"), (80, "восемьдесят восьмидесяти сексен"),
        (90, "девяносто девяноста тоқсан токсан"), (100, "сто ста сотня жүз жуз"),
        (200, "двести двухсот"), (300, "триста трехсот трёхсот"), (400, "четыреста четырехсот четырёхсот"),
        (500, "пятьсот пятисот"), (600, "шестьсот шестисот"), (700, "семьсот семисот"), (800, "восемьсот восьмисот"),
        (900, "девятьсот девятисот")):
    for _f in _forms.split():
        _NUM_WORDS[_f] = _v
# kk «он» (10) is left out: it is also Russian «он» («он двадцать лет председатель»); «сотни» is vague, not 100.
_THOUSAND = {"тысяча", "тысячи", "тысяч", "тысячу", "мың", "мын"}


def number_words(text):
    """The numbers written as words in the text: «около ста двадцати квартир» -> {120}, «жүз жиырма» -> {120},
    «екі жүз» -> {200}, «полторы тысячи» is not handled (rare for a house)."""
    out, total, cur, any_ = set(), 0, 0, False
    for w in re.findall(rf"{_W}+", norm(text)) + [""]:
        if w in _NUM_WORDS:
            v = _NUM_WORDS[w]
            # kk puts the multiplier first: «екі жүз» = 2 * 100
            cur = cur * v if v == 100 and 0 < cur < 10 and w in ("жүз", "жуз") else cur + v
            any_ = True
        elif w in _THOUSAND:
            total, cur, any_ = total + (cur or 1) * 1000, 0, True
        else:
            if any_:
                out.add(total + cur)
            total, cur, any_ = 0, 0, False
    return out


def apartments_supported(n, quote, asked):
    q = norm(quote)
    # «1 200 квартир» is 1200; «дом 5 120 квартир» still offers 120; «около ста квартир» is 100
    numbers = ({int(re.sub(r"\s", "", d)) for d in re.findall(r"\d[\d ]*\d|\d", q)}
               | {int(d) for d in re.findall(r"\d+", q)} | number_words(q))
    if n not in numbers:
        return False
    if re.search(OWN_FLAT_RE.format(n=n, w=_W), q):
        return False
    return bool(APT_RE.search(q) or APT_RE.search(asked))


def _tokens(s):
    return re.findall(rf"{_W}+|\d+", norm(s))


def house_supported(house, quote, asked):
    """Every word and number of the value is the person's own (any order: «Туран 12» from «дом 12 по Туран»), the
    value is more than a city, and the quote names a house or answers the assistant's question about it."""
    words, q = _tokens(house), set(_tokens(quote))
    # a word may be the stem of the person's word (Kazakh and Russian endings: «үй» in «үйде»), a number is exact
    if not words or not all(w in q or (not w.isdigit() and len(w) >= 2 and any(t.startswith(w) for t in q))
                            for w in words):
        return False
    if all(any(w.startswith(c) for c in CITIES) for w in words):
        return False
    return bool(HOUSE_RE.search(norm(quote)) or DIGIT_RE.search(quote) or HOUSE_RE.search(asked))


def validate(content, turns, since_id):
    """The model's JSON -> {field: {"value", "quote", "message_id"}} for the facts code accepts."""
    try:
        d = json.loads(content or "{}")
    except ValueError:
        return {}
    if not isinstance(d, dict):
        return {}
    out = {}
    role, quote = d.get("role"), str(d.get("role_quote") or "")
    t = _find_turn(quote, turns, since_id) if role in ROLES else None
    if t:
        asked = asked_before(turns, t["id"])
        if not role_supported(role, quote, asked) and role in ("OWNER", "TENANT"):
            role = "RESIDENT"  # «живу в 45 квартире» says resident; owner or tenant needs the person's word for it
        if role_supported(role, quote, asked):
            out["role"] = {"value": role, "quote": quote.strip()[:120], "message_id": t["id"]}
    house, quote = str(d.get("house") or "").strip(), str(d.get("house_quote") or "")
    t = _find_turn(quote, turns, since_id) if house and len(house) <= 120 else None
    if t and house_supported(house, quote, asked_before(turns, t["id"])):
        out["house"] = {"value": house.rstrip(" .,"), "quote": quote.strip()[:120], "message_id": t["id"]}
    try:
        n = int(d.get("apartments") or 0)
    except (TypeError, ValueError):
        n = 0
    quote = str(d.get("apartments_quote") or "")
    t = _find_turn(quote, turns, since_id) if 0 < n <= MAX_APARTMENTS else None
    if t and apartments_supported(n, quote, asked_before(turns, t["id"])):
        out["apartments"] = {"value": n, "quote": quote.strip()[:120], "message_id": t["id"]}
    return out


def merge(known, found):
    """(profile, changed field names). A found value replaces the known one when it differs, except a value the
    operator set (source "operator", group-watcher /role): only the operator changes that."""
    profile, changed = dict(known or {}), []
    for f in FIELDS:
        if (profile.get(f) or {}).get("source") == "operator":
            continue
        if f in found and (profile.get(f) or {}).get("value") != found[f]["value"]:
            profile[f] = found[f]
            changed.append(f)
    return profile, changed


def extract(turns, since_id, known, call):
    """One model call over the dialog; returns (profile, changed fields). call(system, user, schema) -> JSON text."""
    system, user = build_prompt(turns, since_id, known or {})
    return merge(known, validate(call(system, user, SCHEMA), turns, since_id))
