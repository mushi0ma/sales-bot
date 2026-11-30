"""Level 4 of the dialog core: every reply of the seller is checked in code after it is sent.

The model writes the words, so what it must never say is checked here, by rules and not by another model:
  price        a sum of money that is not printed in the catalog or the knowledge pages (an invented tariff)
  timeframe    a promise of time («в ближайшее время», «через час», «в течение 2 дней»): no such fact exists
  guarantee    a promise of a result («гарантируем кворум»)
  bot          «я бот», «искусственный интеллект»: the seller is «цифровой помощник e-KNOT»
  markdown     bold, headers or rules: it is a messenger, not a page
  handoff      the dialog passed to a manager before the person said who they are for the house (stage ROLE_UNKNOWN)
group-watcher leaves the operator a private note with what was found and counts it for the report. The reply has
already gone out: this is a tripwire for prompt and model drift, not a filter.

Stdlib only, no I/O.
"""
import re

MONEY = re.compile(r"(\d[\d\s  ]*\d|\d)\s*(?:тыс\.?\s*)?(?:тенге|теңге|тг\b|₸|kzt)", re.I)
TIMEFRAME = re.compile(r"в\s+ближайшее\s+время|в\s+течение\s+(?:\d+|час|дня|дней|недел|суток|минут)|"
                       r"через\s+(?:\d+\s*)?(?:час|минут|дн|день|недел)|сегодня\s+же|скоро\s+(?:свяж|позвон|напиш)|"
                       r"завтра\s+(?:свяж|позвон|напиш)|жақын\s+арада", re.I)
GUARANTEE = re.compile(r"(?<!не\s)гарантир(?:уем|ую|ует|овано|ованно)|кепілдік\s+береміз", re.I)
BOT = re.compile(r"\bя\s*[—-]?\s*бот\b|искусственн\w+\s+интеллект|языков\w+\s+модел|\bнейросет", re.I)
MARKDOWN = re.compile(r"\*\*|^#{1,6}\s|^-{3,}\s*$|__\w", re.M)
HANDOFF = re.compile(r"переда\w*\s+(?:ваш\s+|наш\s+|этот\s+)?(?:диалог|вопрос|заявк\w*|обращени\w*)\s+\w*\s*менеджер|"
                     r"менеджер\w*\s+свяжется|менеджерге\s+беремін", re.I)


def digits(s):
    return re.sub(r"\D", "", s)


def allowed_sums(*texts):
    """Every number printed next to a currency, or on its own line as a tariff, in the catalog and pages."""
    out = set()
    for t in texts:
        out |= {digits(m.group(1)) for m in MONEY.finditer(t)}
        out |= {digits(n) for n in re.findall(r"^\s*(\d{1,3}(?:[\s ]\d{3})+|\d{4,})\s*$", t, re.M)}
    return {n for n in out if n}


def check(text, sums, stage=None, person_text=""):
    """The issues of one reply: [(code, the words that triggered it)]. `sums`: allowed_sums of the catalog;
    `stage`: stages.stage() of the person when known; `person_text`: what the person wrote (their own figures and
    a request for a human are theirs, not the seller's)."""
    issues = []
    theirs = {digits(m.group(1)) for m in MONEY.finditer(person_text or "")}
    for m in MONEY.finditer(text):
        n = digits(m.group(1))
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
