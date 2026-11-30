"""Level 4 of the dialog core: every reply of the seller is checked in code after it is sent.

The model writes the words, so what it must never say is checked here, by rules and not by another model:
  price        a sum of money that is not printed in the catalog or the knowledge pages (an invented tariff)
  timeframe    a promise of time («в ближайшее время», «через час», «в течение 2 дней»): no such fact exists
  guarantee    a promise of a result («гарантируем кворум»)
  bot          «я бот», «искусственный интеллект»: the seller is «цифровой помощник e-KNOT»
  markdown     bold, headers or rules: it is a messenger, not a page
  handoff      the dialog passed to a manager before the person said who they are for the house (stage ROLE_UNKNOWN)
Two places use it. Before delivery, agents asks group-watcher (its external guardrail check, POST /guardrail) and
`guard()` returns the reply with the broken part cut out: a promised time is struck from the sentence, a sentence with an
invented sum, a guarantee or «я бот» is dropped, markup is stripped. After delivery, group-watcher runs `check()` on
what went out and leaves the operator a private note; the handoff rule lives only there, since the transfer has
already happened by the time the closing line is judged.

Stdlib only, no I/O.
"""
import re

MONEY = re.compile(r"(\d{1,3}(?:[\s\u00a0\u202f.,]\d{3})+|\d+)\s*(тыс\.?\s*|мың\s*)?(?:тенге|теңге|тг\b|₸|kzt)",
                   re.I)
TIMEFRAME = re.compile(r"в\s+ближайшее\s+время|в\s+течение\s+(?:\d+\s*)?(?:час|дн|день|недел|сут|минут)\w*|"
                       r"через\s+(?:\d+\s*)?(?:час|минут|дн|день|недел)\w*|сегодня\s+же|"
                       r"(?:скоро|завтра)(?=\s+(?:свяж|позвон|напиш|перезвон))|жақын\s+арада", re.I)
GUARANTEE = re.compile(r"(?<!не\s)гарантир(?:уем|ую|ует|овано|ованно)|кепілдік\s+береміз", re.I)
BOT = re.compile(r"\bя\s*[—-]?\s*бот\b|искусственн\w+\s+интеллект|языков\w+\s+модел|\bнейросет", re.I)
MARKDOWN = re.compile(r"\*\*|^#{1,6}\s|^-{3,}\s*$|__\w", re.M)
HANDOFF = re.compile(r"переда\w*\s+(?:ваш\s+|наш\s+|этот\s+)?(?:диалог|вопрос|заявк\w*|обращени\w*)\s+\w*\s*менеджер|"
                     r"менеджер\w*\s+свяжется|менеджерге\s+беремін", re.I)


def digits(s):
    return re.sub(r"\D", "", s)


def amount(m):
    """The sum a MONEY match names, as digits: «12 тыс. тенге» is 12000."""
    n = digits(m.group(1)).lstrip("0") or "0"
    return n + "000" if m.group(2) and n != "0" else n


def allowed_sums(*texts):
    """Every number printed next to a currency, or on its own line as a tariff, in the catalog and pages."""
    out = set()
    for t in texts:
        out |= {amount(m) for m in MONEY.finditer(t)}
        out |= {digits(n) for n in re.findall(r"^\s*(\d{1,3}(?:[\s ]\d{3})+|\d{4,})\s*$", t, re.M)}
    return {n for n in out if n}


def check(text, sums, stage=None, person_text=""):
    """The issues of one reply: [(code, the words that triggered it)]. `sums`: allowed_sums of the catalog;
    `stage`: stages.stage() of the person when known; `person_text`: what the person wrote (their own figures and
    a request for a human are theirs, not the seller's)."""
    issues = []
    theirs = {amount(m) for m in MONEY.finditer(person_text or "")} | {  # «долг 150 000» without a currency too
        digits(n) for n in re.findall(r"\d{1,3}(?:[\s\u00a0\u202f.,]\d{3})+|\d+", person_text or "")}
    for m in MONEY.finditer(text):
        n = amount(m)
        if n not in sums and n not in theirs and n != "0":
            issues.append(("price", m.group(0).strip()))
    for code, rx in (("timeframe", TIMEFRAME), ("guarantee", GUARANTEE), ("bot", BOT), ("markdown", MARKDOWN)):
        m = rx.search(text)
        if m:
            issues.append((code, m.group(0).strip()))
    m = HANDOFF.search(text)
    asked_human = re.search(r"менеджер|человек|оператор|позвоните|свяжитесь", person_text or "", re.I)
    if m and stage == "ROLE_UNKNOWN" and not asked_human:
        issues.append(("handoff", m.group(0).strip()))
    return issues


LABELS = {"price": "сумма не из каталога", "timeframe": "обещан срок", "guarantee": "обещана гарантия",
          "bot": "назвался ботом/ИИ", "markdown": "разметка", "handoff": "передал менеджеру, не узнав роль"}


def note(issues):
    return "⚠️ Проверка ответа продавца: " + "; ".join(f"{LABELS[c]} («{w}»)" for c, w in issues)


SENTENCE = re.compile(r"(?<=[.!?…])\s+|\n+")
FALLBACK = {"ROLE_UNKNOWN": "Точную сумму для вашего дома назовёт менеджер e-KNOT. Подскажите, вы председатель, "
                            "член совета или жилец?",
            None: "Точную сумму для вашего дома назовёт менеджер e-KNOT."}


def strip_markdown(text):
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text, flags=re.S)
    text = re.sub(r"__(.+?)__", r"\1", text, flags=re.S)
    text = re.sub(r"^#{1,6}\s+", "", text, flags=re.M)
    text = re.sub(r"^-{3,}\s*$\n?", "", text, flags=re.M)
    return text.replace("**", "")


def guard(text, sums, person_text="", stage=None):
    """Before delivery: (decision, text, issues). decision 'allow' keeps the reply as written; 'replace' gives the
    reply with every broken part removed. Never a block: the person always gets an answer."""
    issues = [i for i in check(text, sums, None, person_text) if i[0] != "handoff"]
    if not issues:
        return "allow", text, []
    codes = {c for c, _ in issues}
    out = strip_markdown(text) if "markdown" in codes else text
    if "timeframe" in codes:  # «Менеджер свяжется с вами в ближайшее время.» -> «Менеджер свяжется с вами.»
        out = TIMEFRAME.sub("", out)
        out = re.sub(r"[ \t]+([.,!?])", r"\1", re.sub(r"[ \t]{2,}", " ", out))
    drop = [w for c, w in issues if c in ("price", "guarantee", "bot")]
    if drop:
        parts = [p for p in SENTENCE.split(out) if p.strip()]
        out = " ".join(p for p in parts if not any(w in p for w in drop)
                       and not (BOT.search(p) or GUARANTEE.search(p)))
    out = out.strip()
    if "price" in codes and not MONEY.search(out):
        out = (out + " " if out else "") + FALLBACK.get(stage, FALLBACK[None])
    if not out:
        out = FALLBACK.get(stage, FALLBACK[None])
    return "replace", out, issues
