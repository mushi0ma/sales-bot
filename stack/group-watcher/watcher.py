#!/usr/bin/env python3
"""group-watcher: finds e-KNOT sales needs in WhatsApp and Telegram groups and offers the matching service in a private
message. Telegram groups reach Chatwoot through tg-userbot as group conversations of its API inbox (TG_INBOX_ID),
so everything below holds for them too; the private offer goes through that inbox, as a Telegram message.

Chatwoot account webhook (message_created, HMAC-signed) -> this service:
  1. keeps the incoming messages of group conversations that carry the label WATCH_LABEL. Other groups are ignored:
     the operator allows a group by labelling it, as tg-userbot's `/salesbot allow`;
  2. every BATCH_SECONDS, per group: a cheap ru/kk keyword prefilter, then ONE Gemini Flash-Lite call (through
     LiteLLM) over the new messages with a few earlier ones as context. Authors go to the model as «A», «B», ...,
     never by name or phone. The answer is a JSON list of needs {message, service, confidence, quote};
  3. per need: a private note in the group conversation (the operator's card), then the send policy (opt-out, one
     offer per contact per OFFER_COOLDOWN_DAYS, quiet hours, daily cap, SEND_MODE) and path A: a private WhatsApp
     message to the author through Chatwoot, handed back to the agent with the «Вернуть боту» macro so the agent
     answers the reply.
  A question to the chat about e-KNOT (price, tariff, how a service works, Аудитор ЖКХ) is answered in the group
  itself, under the question, at once (faq.py: cached answers by meaning, else the knowledge material); no private
  offer is sent for a message answered there. What the group answers itself (a member's WhatsApp reply to a
  question) is remembered for that group: everyone who asks the same later, and those who asked it in the last
  hours, get that answer quoted with its author. Every asker gets a reply, not only the first.
  «стоп» / «тоқта» from a member, in the group or in private, opts them out and deletes their stored messages.
  SEND_MODE: auto (send), approve (the card asks for a private note `/offer N` or `/skip N`), dry (cards only).

Stdlib only. State: SQLite at DB_PATH. Logs carry ids, lengths and statuses, never message text or names.
CLI: watcher.py serve | stats | eval SAMPLES.json (classifier precision/recall on labelled sample messages)
     | forget CONTACT_ID (tests: drop the contact's opt-out, offers and cooldown, untick the Chatwoot attribute)
     | report [DAYS] (metrics for the daily report over the last DAYS days, default 1: funnel from group message to
       lead, delivery and read status, replies within 24 h, opt-outs; reads offer conversations from Chatwoot)
     | faq (cached group answers) | faq-ask "QUESTION" (what the group would get; caches, posts nothing)
     | faq-off ID (retire a cached answer)
     | events-backfill (replay needs, offers, replies, handoffs, opt-outs into the cards in Twenty; idempotent)
     | profile CONTACT_ID (what the person said about themselves: role, house, apartments, with quotes)
     | portrait CONTACT_ID [--save] (portrait.py: their portrait and buyer rating; without --save nothing is written)
     | portraits (everyone's rating, highest first)
     | rating-report (the rating from the groups alone against offers, replies, leads, opt-outs: is it right?)
     | dialog-eval SAMPLES.json (level 1 with the real model on labelled private-chat snippets)
     | reply-audit [PAGES] (level 4 over the seller's past replies in Chatwoot: invented sums, promised times...)

Private chats (DIALOG_EXTRACT): the person's role, house and apartment count, extracted by dialog/extract.py and
checked against their own words, go to the contact attribute salesbot_profile (the seller sees it) and the card.
"""
import hashlib, hmac, json, logging, os, re, sqlite3, statistics, sys, threading, time, urllib.error, urllib.request
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

E = os.environ.get
CW_URL = E("CW_URL", "http://cw-rails:3000").rstrip("/")
CW_ACCOUNT_ID = E("CW_ACCOUNT_ID", "1")
CW_TOKEN = E("CW_API_TOKEN", "")
WEBHOOK_SECRET = E("WEBHOOK_SECRET", "")
LLM_URL = E("LLM_URL", "http://litellm:4000/v1").rstrip("/")
LLM_KEY = E("LLM_KEY", "")
LLM_MODEL = E("LLM_MODEL", "gemini-3.5-flash-lite")
DB_PATH = E("DB_PATH", "/data/watcher.db")
CATALOG_PATH = E("CATALOG_PATH", os.path.join(os.path.dirname(os.path.abspath(__file__)), "services.json"))
WATCH_LABEL = E("WATCH_LABEL", "salesbot-watch")
SEND_MODE = E("SEND_MODE", "approve")
BATCH_SECONDS = int(E("BATCH_SECONDS", "20"))
BATCH_MAX = int(E("BATCH_MAX", "20"))
CONTEXT_MESSAGES = int(E("CONTEXT_MESSAGES", "6"))
MIN_CONFIDENCE = float(E("MIN_CONFIDENCE", "0.7"))
OFFER_COOLDOWN_DAYS = int(E("OFFER_COOLDOWN_DAYS", "7"))
DAILY_SEND_CAP = int(E("DAILY_SEND_CAP", "20"))
QUIET_HOURS = E("QUIET_HOURS", "21-9")  # local hours [start, end): no sends
# Testers (contacts with TESTER_ATTR) test in the evening and again and again: a longer day and a short cooldown.
# Real residents keep QUIET_HOURS and OFFER_COOLDOWN_DAYS.
TESTER_QUIET_HOURS = E("TESTER_QUIET_HOURS", "23-8")
TESTER_COOLDOWN_MINUTES = int(E("TESTER_COOLDOWN_MINUTES", "30"))
# `/call CAMPAIGN` in a private note of a person's conversation: the voice agent rings them (campaigns.json of voice).
VOICE_URL = E("VOICE_URL", "http://voice:8090").rstrip("/")
CAMPAIGNS_PATH = E("CAMPAIGNS_PATH", "/app/campaigns.json")
UTC_OFFSET = int(E("UTC_OFFSET", "5"))  # Kazakhstan
HOLD_MAX_HOURS = int(E("HOLD_MAX_HOURS", "14"))  # a need held for quiet hours expires after this
MESSAGES_KEEP_DAYS = int(E("MESSAGES_KEEP_DAYS", "30"))  # stored group messages (prune)
HANDBACK_MACRO = E("HANDBACK_MACRO", "🤖 Вернуть боту")
OPTOUT_ATTR = "salesbot_optout"
# The agents service does not take our offer into the seller's memory (it was posted before the bot owned the
# conversation), and its memory is per contact, so an older chat can leak in. The offer travels as a conversation
# attribute the seller's prompt shows (bootstrap.py: attributeContext), which pins the topic of this conversation.
OFFER_ATTR = "salesbot_offer"
# Path A: WhatsApp Web session of the group's number (whatsmeow inbox). Path B: official WhatsApp Cloud API inbox,
# first message as an approved Meta template. SPLIT sends B to odd contact ids and A to even ones (stable per
# person) for the A/B comparison the mentor asked for. Without CLOUD_INBOX_ID everything goes by A.
SEND_PATH = E("SEND_PATH", "A").upper()
CLOUD_INBOX_ID = int(E("CLOUD_INBOX_ID", "0") or 0)
# Telegram groups come through tg-userbot's API inbox (group conversations like WhatsApp's). The offer goes to the
# author's private chat in that same inbox: paths A/B are WhatsApp's. Events say channel "telegram" for the cards.
TG_INBOX_ID = int(E("TG_INBOX_ID", "0") or 0)
TEMPLATES = {"ru": E("TEMPLATE_RU", "eknot_offer_ru"), "kk": E("TEMPLATE_KK", "eknot_offer_kk")}
# What the approved templates say, {{1}} name, {{2}} service, {{3}} link (texts submitted to Meta: docs/SETUP.md).
TEMPLATE_TEXT = {
    "ru": "Здравствуйте, {1}! Это помощник e-KNOT. Вы писали в чате дома о проблеме, и у нас есть подходящий "
          "сервис: {2}. Подробнее: {3}. Если интересно, ответьте на это сообщение. Чтобы больше не получать "
          "сообщения, ответьте «стоп».",
    "kk": "Сәлеметсіз бе, {1}! Бұл e-KNOT көмекшісі. Сіз үй чатында мәселе туралы жаздыңыз, бізде лайықты қызмет "
          "бар: {2}. Толығырақ: {3}. Қызықты болса, осы хабарламаға жауап беріңіз. Хабарламалар алмау үшін «стоп» "
          "деп жазыңыз.",
}
TESTER_ATTR = "salesbot_tester"
# Test environment: whoever writes in a watched group (whose description says a test bot reads it) becomes a tester,
# so the seller answers them in private without an operator ticking each classmate by hand. Off outside tests.
AUTO_TESTERS = E("AUTO_TESTERS", "false").lower() == "true"
# The seller's Chatwoot agent bot (bootstrap.py SELLER_NAME): only its private notes in a person's conversation are
# a handoff to a manager (seller-prompt.md). Notes of any other bot never touch the sales funnel.
SELLER_BOT = E("SELLER_BOT_NAME", "Продавец e-KNOT (тест)")
# Level 1 of the dialog core (dialog/extract.py): role, house and apartments from the person's private messages,
# checked by code, kept per contact, shown to the seller (contact attribute PROFILE_ATTR, bootstrap.py
# attributeContext) and on the card (event profile.updated). off | testers (contacts the seller answers in the test
# env) | all. The dialog is read DIALOG_DEBOUNCE_SECONDS after the person's last message (a quick burst is one call),
# so that the facts land before the seller's own debounce (bootstrap.py SELLER_DEBOUNCE) builds its reply.
DIALOG_EXTRACT = E("DIALOG_EXTRACT", "testers")
DIALOG_DEBOUNCE = float(E("DIALOG_DEBOUNCE_SECONDS", "0.8"))
AUDIO_RETRY, AUDIO_TRIES = 1.5, 20  # a voice note without its transcription yet: read again every 1.5 s, up to 30 s
PROFILE_ATTR = "salesbot_profile"
# The portrait and buyer rating (portrait.py): for the operator in the contact panel; the seller bot does not see it
# (bootstrap.py attributeContext lists what it sees).
PORTRAIT_ATTR = "salesbot_portrait"
CW_PUBLIC = E("CW_PUBLIC_URL", "").rstrip("/")  # links in the operator's hints
# agents reads contact attributes from its own mirror, refreshed only by its bot's webhooks. A change of a conversation
# attribute sends conversation_updated, which carries the contact with its new attributes: so after writing the
# profile we stamp this conversation attribute (a time, no personal data) and the seller sees the facts this turn.
PROFILE_STAMP_ATTR = "salesbot_profile_at"
NEXT_ATTR = "salesbot_next"  # level 3: the next step of the sale for the seller (dialog/policy.py)
# The knowledge passages for the person's last message, found while the seller's window is still open: the seller
# answers from them without its own search step (prompt rule 1). KB_PREFETCH=off turns it off.
KB_ATTRS = ("salesbot_kb", "salesbot_kb_more")  # Chatwoot keeps at most 1500 characters per attribute value
KB_PREFETCH = E("KB_PREFETCH", "on") != "off"
SELLER_KB_NAME = E("SELLER_KB_NAME", "Услуги e-KNOT (eknot.me)")
KB_HITS, KB_PART = 4, 1450
# After the seller's handoff_to_human the conversation is `open` and the seller is silent until a person hands it
# back. If the person writes again and nobody but the seller has answered them for this long, the conversation goes
# back to the seller (agents API: return + reengage, so the waiting message is answered; seller-prompt.md rule 10).
AGENTS_URL = E("AGENTS_URL", "http://agents:3000/api").rstrip("/")
AGENTS_KEY = E("AGENTS_KEY", "")
HANDOFF_WAIT = int(E("HANDOFF_WAIT_SECONDS", "300"))
TESTER_HANDOFF_WAIT = int(E("TESTER_HANDOFF_WAIT_SECONDS", "20"))
MAX_SKEW = 300

log = logging.getLogger("group-watcher")
STOP_RE = re.compile(r"^\s*(стоп|stop|тоқта|токта|отписаться|отписка)\s*[.!]*\s*$", re.I)
LOCAL = timezone(timedelta(hours=UTC_OFFSET))


def load_catalog(path=CATALOG_PATH):
    with open(path, encoding="utf-8") as f:
        services = json.load(f)["services"]
    return {s["id"]: s for s in services}


CATALOG = load_catalog()
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # -I leaves the script's folder off sys.path
import faq as faqmod  # noqa: E402
import portrait as portraitmod  # noqa: E402
import hints as hintsmod  # noqa: E402

sys.path.insert(1, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "dialog"))  # repo layout; /app in the image
import extract as dialogx  # noqa: E402
import stages as dialog_stages  # noqa: E402
import policy as dialog_policy  # noqa: E402
import check as dialog_check  # noqa: E402
import tariff as dialog_tariff  # noqa: E402

# Events to the orchestrator (the resident's card and funnel in Twenty): need.detected, offer.sent, dm.replied,
# lead.handoff, optout; review.rated (an operator's /rate, for the analyst). Set in `serve` (events/outbox.py, mounted next to this file); None in tests and CLI.
EVENTS = None


_sim = set()  # contacts of tests/live_*.py (identifier sim:...): the run is real, but no card in the CRM


def emit(type, contact_id, data=None, **kw):
    if EVENTS is not None and contact_id not in _sim:
        try:
            EVENTS.emit(type, contact_id, data, **kw)
        except Exception as e:  # the card is a side channel: never break the group flow for it
            log.warning("event %s: %s", type, str(e)[:160])


def service_name(service, catalog=None):
    return ((catalog or CATALOG).get(service) or {}).get("name") or service


# ---------------------------------------------------------------- storage

SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY,            -- Chatwoot message id
  conv_id INTEGER NOT NULL,          -- Chatwoot conversation display id (the group thread)
  inbox_id INTEGER NOT NULL,
  group_name TEXT,
  contact_id INTEGER NOT NULL,       -- the author
  author TEXT,
  text TEXT NOT NULL,
  created_at REAL NOT NULL,
  state TEXT NOT NULL DEFAULT 'new'  -- new | done
);
CREATE INDEX IF NOT EXISTS messages_conv ON messages(conv_id, state, id);
CREATE TABLE IF NOT EXISTS needs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  message_id INTEGER UNIQUE NOT NULL,
  conv_id INTEGER NOT NULL, inbox_id INTEGER NOT NULL, contact_id INTEGER NOT NULL,
  author TEXT, group_name TEXT, service TEXT NOT NULL, confidence REAL NOT NULL, quote TEXT, lang TEXT,
  message_at REAL NOT NULL, found_at REAL NOT NULL,
  status TEXT NOT NULL,              -- sent | awaiting | held | skipped:<why> | failed:<why>
  path TEXT, offer_conv_id INTEGER, sent_at REAL
);
CREATE TABLE IF NOT EXISTS optout (contact_id INTEGER PRIMARY KEY, at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS testers (contact_id INTEGER PRIMARY KEY, at REAL NOT NULL);  -- TESTER_ATTR seen or set
-- dialog/extract.py: what the person said about themselves ({field: {value, quote, message_id}}), deleted on «стоп»
CREATE TABLE IF NOT EXISTS profiles (contact_id INTEGER PRIMARY KEY, data TEXT NOT NULL, updated_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS dialog_seen (conv_id INTEGER PRIMARY KEY, last_id INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS guard_fixes (id INTEGER PRIMARY KEY, conv_id INTEGER, at REAL NOT NULL,
                                        codes TEXT NOT NULL);  -- replies fixed before delivery (POST /guardrail)
-- a seller handoff (its private note), for the rating report: did hot residents become leads more often
CREATE TABLE IF NOT EXISTS handoffs (conv_id INTEGER PRIMARY KEY, contact_id INTEGER NOT NULL, at REAL NOT NULL);
-- the rating of someone who said «стоп», without who they were (their portrait is deleted): for the rating report
CREATE TABLE IF NOT EXISTS optout_tiers (tier TEXT, prior TEXT, at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS hints_sent (at REAL NOT NULL, trigger TEXT NOT NULL, contact_id INTEGER);
CREATE TABLE IF NOT EXISTS callbacks_done (key TEXT PRIMARY KEY, at REAL NOT NULL, status TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS reply_checks (message_id INTEGER PRIMARY KEY, conv_id INTEGER NOT NULL, at REAL NOT NULL,
                                         codes TEXT NOT NULL);  -- level 4: every seller reply checked, '' = clean
"""

_db_lock = threading.Lock()
_db = None


def db():
    global _db
    if _db is None:
        _db = sqlite3.connect(DB_PATH, check_same_thread=False, isolation_level=None)
        _db.row_factory = sqlite3.Row
        _db.executescript(SCHEMA + faqmod.SCHEMA + portraitmod.SCHEMA)
        faqmod.Faq.migrate(_db)
        if "prior" not in {c[1] for c in _db.execute("PRAGMA table_info(portraits)")}:
            _db.execute("ALTER TABLE portraits ADD COLUMN prior INTEGER")
    return _db


def q(sql, args=()):
    with _db_lock:
        return db().execute(sql, args).fetchall()


def x(sql, args=()):
    with _db_lock:
        return db().execute(sql, args).lastrowid


# ---------------------------------------------------------------- pure logic (tested in test_watcher.py)

def verify_signature(secret, ts, sig, raw, now=None):
    """Chatwoot signs `{ts}.{body}` with HMAC-SHA256 (lib/webhooks/trigger.rb). No secret configured -> refuse all."""
    if not secret or not ts.isdigit() or abs((now or time.time()) - int(ts)) > MAX_SKEW:
        return False
    want = "sha256=" + hmac.new(secret.encode(), ts.encode() + b"." + raw, hashlib.sha256).hexdigest()
    return hmac.compare_digest(sig or "", want)


def is_stop(text):
    return bool(STOP_RE.match(text or ""))


def prefilter(text, catalog=CATALOG):
    """Services whose keyword roots occur in the text. Empty -> the message never reaches the model."""
    t = (text or "").lower().replace("ё", "е")
    if len(t.strip()) < 8:
        return []
    return [sid for sid, s in catalog.items() if any(r.replace("ё", "е") in t for r in s["roots"])]


def in_quiet_hours(now_utc, spec=QUIET_HOURS):
    start, end = (int(v) for v in spec.split("-"))
    h = now_utc.astimezone(LOCAL).hour
    return (start <= h or h < end) if start > end else (start <= h < end)


def local_midnight_ts(now_utc):
    d = now_utc.astimezone(LOCAL)
    return d.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


def cooldown_secs(tester):
    return TESTER_COOLDOWN_MINUTES * 60 if tester else OFFER_COOLDOWN_DAYS * 86400


def quiet_for(now_utc, tester):
    return in_quiet_hours(now_utc, TESTER_QUIET_HOURS if tester else QUIET_HOURS)


def decide(need, now_utc, *, mode, opted_out, last_offer_at, sent_today, tester=False):
    """-> (status, why). Order matters: a person's refusal beats everything, the operator's mode comes last."""
    if opted_out:
        return "skipped", "optout"
    if need["confidence"] < MIN_CONFIDENCE:
        return "skipped", "low_confidence"
    if last_offer_at and now_utc.timestamp() - last_offer_at < cooldown_secs(tester):
        return "skipped", "cooldown"
    if sent_today >= DAILY_SEND_CAP:
        return "skipped", "daily_cap"
    if mode == "dry":
        return "skipped", "dry_run"
    if mode == "approve":
        return "awaiting", ""
    if quiet_for(now_utc, tester):
        return "held", "quiet_hours"
    return "send", ""


def pseudonyms(rows):
    """contact_id -> «A», «B», ... in order of first appearance: the model never sees names or phones."""
    out = {}
    for r in rows:
        if r["contact_id"] not in out:
            n = len(out)
            out[r["contact_id"]] = chr(65 + n % 26) + (str(n // 26) if n >= 26 else "")
    return out


def build_prompt(context_rows, new_rows, catalog=CATALOG):
    names = pseudonyms(list(context_rows) + list(new_rows))
    services = "\n".join(f"- {sid}: {s['name']}. Что даёт: {s['what']} Признаки потребности: {s['signals']}"
                         for sid, s in catalog.items())
    system = (
        "Ты анализируешь переписку жильцов многоквартирного дома в Казахстане (русский или казахский язык) и находишь "
        "сообщения, где автор САМ описывает проблему или потребность, которую решает одна из услуг e-KNOT.\n"
        f"Услуги:\n{services}\n\n"
        "Правила:\n"
        "- Отмечай только сообщения с пометкой NEW. CONTEXT дан лишь для понимания (например, ответ «у нас тоже» на "
        "чужую жалобу — это потребность автора ответа).\n"
        "- Не отмечай: шутки, приветствия, благодарности, вопросы не по теме, случаи, когда услугой уже пользуются, "
        "советы другим без своей проблемы.\n"
        "- Не отмечай аварии, где сейчас опасность для людей (газ, пожар, человек застрял, искрит проводка): там "
        "нужна экстренная служба, а не предложение услуги. Обычная поломка или протечка без угрозы — отмечай.\n"
        "- Вывоз мусора и уборка двора — работа акимата и подрядчика, а не услуг e-KNOT: не отмечай.\n"
        "- Потребность бывает и в рабочем вопросе совета или председателя: лист присутствия и запись собрания — "
        "online_meetings, квитанция после оплаты и оплата картой — payments, ручное разнесение платежей в 1С или "
        "бухгалтерии — accounting, статус поданной заявки — dispatcher, жиналысты өзіміз бастау (созвать самим) — "
        "convening_assembly.\n"
        "- Одно сообщение — не больше одной услуги, самой подходящей.\n"
        "- confidence от 0 до 1: 0.9+ — явная проблема из признаков, 0.7 — вероятная, ниже 0.5 — не выдавай вовсе.\n"
        "- quote — дословный отрывок сообщения до 120 символов.\n"
        "- lang — ru, kk или other.\n"
        "Если подходящих сообщений нет, верни пустой список."
    )
    lines = [f"{r['id']} CONTEXT {names[r['contact_id']]}: {r['text']}" for r in context_rows]
    lines += [f"{r['id']} NEW {names[r['contact_id']]}: {r['text']}" for r in new_rows]
    return system, "\n".join(lines)


def response_schema(catalog=CATALOG):
    return {"type": "object", "required": ["needs"], "properties": {"needs": {"type": "array", "items": {
        "type": "object", "required": ["message_id", "service", "confidence", "quote", "lang"],
        "properties": {"message_id": {"type": "integer"}, "service": {"type": "string", "enum": list(catalog)},
                       "confidence": {"type": "number"}, "quote": {"type": "string"},
                       "lang": {"type": "string", "enum": ["ru", "kk", "other"]}}}}}}


def parse_needs(content, new_rows, catalog=CATALOG):
    """Validate the model's JSON: only NEW messages, known services, one need per message, a quote that is really
    in the message (else its first 120 characters)."""
    by_id = {r["id"]: r for r in new_rows}
    try:
        items = json.loads(content).get("needs") or []
    except (ValueError, AttributeError):
        return []
    out, seen = [], set()
    for it in items:
        if not isinstance(it, dict):
            continue
        try:
            mid, conf = int(it.get("message_id")), float(it.get("confidence"))
        except (TypeError, ValueError):
            continue
        sid = it.get("service")
        if mid not in by_id or mid in seen or sid not in catalog:
            continue
        seen.add(mid)
        text = by_id[mid]["text"]
        quote = (it.get("quote") or "").strip().strip("«»\"")
        if not quote or quote not in text:
            quote = text[:120]
        out.append({"message_id": mid, "service": sid, "confidence": max(0.0, min(1.0, conf)),
                    "quote": quote[:120], "lang": it.get("lang") if it.get("lang") in ("ru", "kk") else "other"})
    return out


def channel_of(inbox_id):
    """Event data naming the channel when it is not WhatsApp (funnel.channel_for)."""
    return {"channel": "telegram"} if TG_INBOX_ID and inbox_id == TG_INBOX_ID else {}


def choose_path(contact_id, mode=None, cloud_inbox=None, inbox_id=None):
    mode = SEND_PATH if mode is None else mode
    cloud_inbox = CLOUD_INBOX_ID if cloud_inbox is None else cloud_inbox
    if not cloud_inbox or mode not in ("B", "SPLIT") or channel_of(inbox_id):
        return "A"
    return "B" if mode == "B" or contact_id % 2 else "A"


def first_name(need):
    """A greeting name: the first word of the author's name when it is a name (letters, a hyphen), not a number
    or a nickname like «whoisthat?» (Telegram display names often are)."""
    first = (need.get("author") or "").split()[0] if need.get("author") else ""
    return first if re.fullmatch(r"[^\W\d_]{2,}(-[^\W\d_]+)?", first) else ""


def offer_template(need, catalog=CATALOG):
    """Chatwoot message body for path B: the template call and, as content, the text the resident will see."""
    s = catalog[need["service"]]
    lang = "kk" if need.get("lang") == "kk" else "ru"
    args = [first_name(need) or ("көрші" if lang == "kk" else "сосед"), s["name"], s["url"]]
    return {"content": TEMPLATE_TEXT[lang].format(None, *args),
            "template_params": {"name": TEMPLATES[lang], "language": lang, "category": "MARKETING",
                                "processed_params": {"body": {str(i + 1): a for i, a in enumerate(args)}}}}


def offer_text(need, catalog=CATALOG):
    s = catalog[need["service"]]
    first = first_name(need)
    hello = f"Здравствуйте, {first}!" if first else "Здравствуйте!"
    group = f" «{need['group_name']}»" if need.get("group_name") else ""
    return (f"{hello} Это помощник e-KNOT. Вы писали в группе{group}: «{need['quote']}».\n\n"
            f"{s['offer']}\nПодробнее: {s['url']}\n\n"
            "Если интересно, напишите, расскажу подробнее. Если неактуально, просто ответьте «стоп».")


# ---------------------------------------------------------------- HTTP clients

def _http(method, url, body=None, headers=None, timeout=30):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(url, data, {"Content-Type": "application/json", **(headers or {})}, method=method)
    try:
        with urllib.request.urlopen(r, timeout=timeout) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:
        return e.code, e.read()[:300].decode(errors="replace")
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        return 0, str(e)[:200]


def cw(method, path, body=None):
    return _http(method, f"{CW_URL}/api/v1/accounts/{CW_ACCOUNT_ID}{path}", body, {"api_access_token": CW_TOKEN})


def classify(context_rows, new_rows):
    system, user = build_prompt(context_rows, new_rows)
    st, b = _http("POST", f"{LLM_URL}/chat/completions", {
        "model": LLM_MODEL, "temperature": 0,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "response_format": {"type": "json_schema",
                            "json_schema": {"name": "needs", "schema": response_schema(), "strict": True}},
    }, {"Authorization": f"Bearer {LLM_KEY}"}, timeout=90)
    if st != 200:
        raise RuntimeError(f"LLM HTTP {st}: {str(b)[:200]}")
    return parse_needs(b["choices"][0]["message"]["content"] or "{}", new_rows)


# ---------------------------------------------------------------- Chatwoot actions

def note(conv_id, text):
    st, _ = cw("POST", f"/conversations/{conv_id}/messages", {"content": text, "private": True})
    if st not in (200, 201):
        log.warning("note conversation=%s HTTP %s (is the offers user a member of this inbox? bootstrap.py "
                    "group-watcher)", conv_id, st)
    return st


def card_text(need_id, need, status, why):
    s = CATALOG[need["service"]]
    decision = {
        "sent": "отправлено автору в личку (путь A)",
        "awaiting": f"ждёт одобрения: приватная заметка `/offer {need_id}` — отправить, `/skip {need_id}` — нет",
        "held": "отложено до конца тихих часов",
    }.get(status, f"не отправлено ({why or status})")
    return (f"💡 Потребность #{need_id}: {s['name']} (уверенность {need['confidence']:.2f})\n"
            f"Автор: {need.get('author') or need['contact_id']}\nЦитата: «{need['quote']}»\nРешение: {decision}")


def handback(conv_id):
    """Our message is a person's message to the agents service, so it steps aside (status open). Wait for that, then
    apply the operator's hand-back macro: the agent answers the resident's reply with the offer in its memory."""
    for _ in range(20):
        st, c = cw("GET", f"/conversations/{conv_id}")
        if st == 200 and c.get("status") == "open":
            break
        time.sleep(1)
    st, b = cw("GET", "/macros")
    macros = (b.get("payload", b) if isinstance(b, dict) else b) or []
    m = next((m for m in macros if isinstance(m, dict) and m.get("name") == HANDBACK_MACRO), None)
    if not m:
        log.warning("handback: macro missing (run bootstrap.py operator); conversation %s stays with operators", conv_id)
        return
    st, _ = cw("POST", f"/macros/{m['id']}/execute", {"conversation_ids": [conv_id]})
    log.info("handback conversation=%s macro HTTP %s", conv_id, st)
    if st < 300:
        answer_if_waiting(conv_id)


def answer_if_waiting(conv_id, pause=1.0):
    """A person who wrote while the conversation was `open` (between our message and the hand-back, a second or two)
    was not answered: the agent ignores messages it does not own and the macro only covers the next one."""
    if not AGENTS_KEY:
        return None
    time.sleep(pause)
    st, b = cw("GET", f"/conversations/{conv_id}/messages")
    last_in, last_out = last_public((b or {}).get("payload") or [] if isinstance(b, dict) else [])
    if not last_in or (last_out and last_out["id"] > last_in):
        return None
    aid, st = agents_conversation(conv_id)
    if not aid:
        return None
    est, eb = agents("POST", f"/v1/conversations/{aid}/reengage")
    log.info("handback conversation=%s: the person was waiting, reengage HTTP %s %s", conv_id, est,
             json.dumps(eb.get("outcome") if isinstance(eb, dict) else eb, ensure_ascii=False)[:120])
    return est


def offer_context(need, catalog=CATALOG):
    s = catalog[need["service"]]
    return (f"Первое сообщение этого диалога написали мы: предложение услуги «{s['name']}» ({s['url']}). "
            f"Повод: человек написал в группе дома «{(need.get('quote') or '')[:160]}».")[:400]


def send_offer(need_id):
    n = q("SELECT * FROM needs WHERE id=?", (need_id,))[0]
    path = choose_path(n["contact_id"], inbox_id=n["inbox_id"])
    inbox = CLOUD_INBOX_ID if path == "B" else n["inbox_id"]
    st, b = cw("GET", f"/contacts/{n['contact_id']}/contactable_inboxes")
    entries = (b or {}).get("payload", []) if isinstance(b, dict) else []
    src = next((e.get("source_id") for e in entries if (e.get("inbox") or {}).get("id") == inbox), None)
    if not src:
        # Path B needs the phone number; a group member known only by a WhatsApp LID has none. Not re-routed to A:
        # the A/B split would stop being random.
        x("UPDATE needs SET status=?, path=? WHERE id=?", (f"failed:no_contact_inbox_{path}", path, need_id))
        log.warning("need=%s contact=%s: no contact inbox in inbox %s (path %s, HTTP %s)", need_id, n["contact_id"],
                    inbox, path, st)
        return False
    message = offer_template(dict(n)) if path == "B" else {"content": offer_text(dict(n))}
    st, c = cw("POST", "/conversations", {"inbox_id": inbox, "contact_id": n["contact_id"], "source_id": src,
                                          "message": message})
    if st not in (200, 201) or not isinstance(c, dict) or not c.get("id"):
        x("UPDATE needs SET status=?, path=? WHERE id=?", (f"failed:http_{st}", path, need_id))
        log.warning("need=%s: create conversation HTTP %s (path %s)", need_id, st, path)
        return False
    x("UPDATE needs SET status='sent', path=?, offer_conv_id=?, sent_at=? WHERE id=?",
      (path, c["id"], time.time(), need_id))
    log.info("need=%s sent: conversation=%s service=%s path=%s", need_id, c["id"], n["service"], path)
    emit("offer.sent", n["contact_id"], {"service": n["service"], "service_name": service_name(n["service"]),
                                         "need_id": need_id, "path": path, "cw_conversation_id": c["id"],
                                         "text": message.get("content") if isinstance(message, dict) else None,
                                         **channel_of(n["inbox_id"])},
         name=n["author"], house=n["group_name"], once=f"offer:{need_id}")
    st, _ = cw("POST", f"/conversations/{c['id']}/custom_attributes",
               {"custom_attributes": {OFFER_ATTR: offer_context(dict(n)),
                                      NEXT_ATTR: dialog_policy.attribute(load_profile(n["contact_id"]))}})
    if st >= 300:
        log.warning("need=%s: offer attribute HTTP %s", need_id, st)
    else:
        _next_written[c["id"]] = dialog_policy.attribute(load_profile(n["contact_id"]))
    threading.Thread(target=handback, args=(c["id"],), daemon=True).start()
    return True


def policy_inputs(contact_id, now_utc):
    opted = bool(q("SELECT 1 FROM optout WHERE contact_id=?", (contact_id,)))
    last = q("SELECT MAX(sent_at) AS t FROM needs WHERE contact_id=? AND status='sent'", (contact_id,))[0]["t"]
    today = q("SELECT COUNT(*) AS n FROM needs WHERE status='sent' AND sent_at>=?", (local_midnight_ts(now_utc),))[0]["n"]
    tester = bool(q("SELECT 1 FROM testers WHERE contact_id=?", (contact_id,)))
    return {"opted_out": opted, "last_offer_at": last, "sent_today": today, "tester": tester}


def handle_need(need, mode=None):
    now = datetime.now(timezone.utc)
    status, why = decide(need, now, mode=mode or SEND_MODE, **policy_inputs(need["contact_id"], now))
    stored = "held" if status == "held" else ("sent" if status == "send" else status)
    stored_full = f"{stored}:{why}" if stored == "skipped" else stored
    need_id = x("INSERT OR IGNORE INTO needs (message_id, conv_id, inbox_id, contact_id, author, group_name, service, "
                "confidence, quote, lang, message_at, found_at, status) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (need["message_id"], need["conv_id"], need["inbox_id"], need["contact_id"], need.get("author"),
                 need.get("group_name"), need["service"], need["confidence"], need["quote"], need["lang"],
                 need["message_at"], time.time(), "pending" if status == "send" else stored_full))
    if not need_id:
        return
    if need["confidence"] >= MIN_CONFIDENCE:
        note(need["conv_id"], card_text(need_id, need, stored, why))
        emit("need.detected", need["contact_id"], {
            "service": need["service"], "service_name": service_name(need["service"]), "quote": need["quote"],
            "group": need.get("group_name"), "need_id": need_id, "confidence": need["confidence"],
            "decision": stored_full, "cw_conversation_id": need["conv_id"], **channel_of(need["inbox_id"])},
            name=need.get("author"), house=need.get("group_name"), once=f"need:{need_id}", at=need.get("message_at"))
    log.info("need=%s message=%s service=%s conf=%.2f -> %s%s", need_id, need["message_id"], need["service"],
             need["confidence"], status, f" ({why})" if why else "")
    if status == "send":
        send_offer(need_id)


def opt_out(contact_id, conv_id=None, individual=False):
    first = not q("SELECT 1 FROM optout WHERE contact_id=?", (contact_id,))
    x("INSERT OR IGNORE INTO optout (contact_id, at) VALUES (?,?)", (contact_id, time.time()))
    pr = q("SELECT tier, prior FROM portraits WHERE contact_id=?", (contact_id,))
    if pr:  # the rating report keeps only how the rating stood, not who it was
        x("INSERT INTO optout_tiers (tier, prior, at) VALUES (?,?,?)",
          (pr[0]["tier"], portraitmod.tier_of(pr[0]["prior"]), time.time()))
    x("DELETE FROM messages WHERE contact_id=?", (contact_id,))
    FAQ.forget_contact(contact_id)
    forget_profile(contact_id)
    x("UPDATE needs SET status='skipped:optout', quote=NULL WHERE contact_id=? AND status IN ('awaiting','held')",
      (contact_id,))
    cw("PATCH", f"/contacts/{contact_id}", {"custom_attributes": {OPTOUT_ATTR: True}})
    if individual and conv_id:
        # A public reply from us makes the agent step aside in this chat (a person answered): hand it back, so
        # when the person writes again on their own, the seller answers (it sees salesbot_optout and sells
        # nothing, seller-prompt.md rule 9). We never write first after «стоп».
        st, _ = cw("POST", f"/conversations/{conv_id}/messages", {
            "content": "Хорошо, больше не побеспокою. Хорошего дня!"})
        if st not in (200, 201):
            log.warning("optout reply conversation=%s HTTP %s", conv_id, st)
        else:
            handback(conv_id)
    log.info("optout contact=%s", contact_id)
    # The first opt-out carries the key events-backfill uses for the optout table, so a backfill never replays it;
    # a later «стоп» (after the person wrote again) is an event of its own.
    emit("optout", contact_id, {"cw_conversation_id": conv_id, "where": "dm" if individual else "group"},
         once=f"optout:{contact_id}" if first else None)


def operator_command(text):
    m = re.match(r"^\s*/(offer|skip)\s+#?(\d+)\s*$", text or "")
    if not m:
        return
    action, need_id = m.group(1), int(m.group(2))
    rows = q("SELECT * FROM needs WHERE id=?", (need_id,))
    if not rows or rows[0]["status"] not in ("awaiting", "held"):
        log.info("operator /%s %s: not awaiting", action, need_id)
        return
    if action == "skip":
        x("UPDATE needs SET status='skipped:operator' WHERE id=?", (need_id,))
        return
    n = rows[0]
    now = datetime.now(timezone.utc)
    inputs = policy_inputs(n["contact_id"], now)
    if inputs["opted_out"]:
        x("UPDATE needs SET status='skipped:optout' WHERE id=?", (need_id,))
        return
    x("UPDATE needs SET status='pending' WHERE id=?", (need_id,))
    send_offer(need_id)


def campaigns():
    try:
        with open(CAMPAIGNS_PATH, encoding="utf-8") as f:
            return {k: v for k, v in json.load(f).items() if not k.startswith("_")}
    except OSError:
        return {}


def call_refusal(contact, attrs, campaign, known, now_utc, voice):
    """Why the operator's /call must not ring now, or None. Only testers (who agreed), never after «стоп»."""
    if campaign not in known:
        return "повод: " + ", ".join(f"`/call {k}` ({v.get('title', k)})" for k, v in known.items())
    if not contact.get("id"):
        return "в этом диалоге нет контакта"
    if attrs.get(OPTOUT_ATTR) or q("SELECT 1 FROM optout WHERE contact_id=?", (contact["id"],)):
        return "человек написал «стоп», звонить нельзя"
    if not attrs.get(TESTER_ATTR):
        return "звоним только тестировщикам: кнопка «🧪 Допустить к тестам» (макрос) или `/tester on`"
    if not (contact.get("phone_number") or "").strip("+"):
        return "у контакта нет номера"
    if quiet_for(now_utc, True):
        start, end = TESTER_QUIET_HOURS.split("-")
        return f"сейчас не звоним (тестировщикам с {end}:00 до {start}:00 по Астане)"
    if voice is None:
        return "голосовой агент недоступен"
    if voice["active"] >= voice["max_calls"]:
        return f"все линии заняты ({voice['active']} из {voice['max_calls']}), попробуйте через пару минут"
    if voice["today"] >= voice["daily"]:
        return f"дневной лимит звонков исчерпан ({voice['daily']})"
    return None


def call_command(p):
    """/call CAMPAIGN in a private note of a person's (not a group's) conversation: the voice agent rings them.
    The answer is a private note in the same conversation; the call's own note follows when it ends."""
    conv = p.get("conversation") or {}
    m = re.match(r"^\s*/call(?:\s+([a-z0-9_-]+))?\s*$", p.get("content") or "")
    conv_id = conv.get("id")
    if not m or not conv_id:
        return "ignored"
    if conv.get("group_type") == "group":
        note(conv_id, "📞 /call работает в личном диалоге с человеком, не в группе.")
        return "refused:group"
    contact = ((conv.get("meta") or {}).get("sender") or {})
    status, why = place_call(conv_id, contact, m.group(1), f"note-{p.get('id')}")
    status = "refused" if status == "busy" else status
    if status == "refused":
        note(conv_id, f"📞 Не звоню: {why}.")
    elif status == "placed":
        note(conv_id, f"📞 Звоню: повод «{why}». Итог и стенограмма придут сюда заметкой после звонка.")
    else:
        note(conv_id, f"📞 Звонок не начался ({why}).")
    log.info("operator /call conversation=%s campaign=%s %s: %s", conv_id, m.group(1), status, str(why)[:60])
    return status


def place_call(conv_id, contact, campaign, key):
    """The voice agent rings the person of this conversation, after call_refusal's checks.
    ('placed', campaign title) | ('refused', why) | ('busy', why: try again shortly) | ('failed', error)."""
    attrs = {}
    if contact.get("id"):
        st, c = cw("GET", f"/contacts/{contact['id']}")
        c = (c or {}).get("payload") or {} if st == 200 else {}
        attrs, contact = c.get("custom_attributes") or {}, {**contact, **{k: c[k] for k in ("phone_number", "name") if c.get(k)}}
    phone = "".join(ch for ch in (contact.get("phone_number") or "") if ch.isdigit())
    st, voice = _http("GET", f"{VOICE_URL}/outbound?campaign={campaign or 'none'}&peer={phone}", timeout=10)
    voice = voice if st == 200 and isinstance(voice, dict) else None
    why = call_refusal(contact, attrs, campaign, campaigns(), datetime.now(timezone.utc), voice)
    if why:
        busy = voice is None or voice["active"] >= voice["max_calls"]
        return ("busy" if busy else "refused"), why
    st, r = cw("POST", f"/conversations/{conv_id}/voice_agent_call",
               {"campaign": campaign, "name": (contact.get("name") or "")[:60], "key": key})
    if st in (200, 201):
        return "placed", campaigns()[campaign].get("title", campaign)
    err = r.get("error", "") if isinstance(r, dict) else r
    return "failed", f"HTTP {st}: {str(err or '')[:120]}"


def callbacks_tick():
    """Callbacks at the time a person named on a call (voice /callbacks, lead.py): placed through place_call, so the
    same checks hold (tester, «стоп», hours, lines, daily cap). Busy lines: the next minute, within voice's window.
    Each callback once; what happened is a note in the person's conversation."""
    st, b = _http("GET", f"{VOICE_URL}/callbacks", timeout=10)
    if st != 200 or not isinstance(b, dict):
        return
    for c in b.get("due") or []:
        key = f"cb-{c['outcome_id']}"
        conv_id = c.get("conversation_id")
        if q("SELECT 1 FROM callbacks_done WHERE key=?", (key,)):
            continue
        status, why = "refused", "нет диалога в Chatwoot"
        if conv_id:
            st, conv = cw("GET", f"/conversations/{conv_id}")
            contact = (((conv or {}).get("meta") or {}).get("sender") or {}) if st == 200 else {}
            status, why = place_call(conv_id, contact, c["campaign"], key)
        if status == "busy":
            continue
        x("INSERT OR IGNORE INTO callbacks_done (key, at, status) VALUES (?,?,?)", (key, time.time(), status))
        asked = f"просил перезвонить: «{c.get('callback') or 'время'}»"
        if conv_id:
            note(conv_id, f"📞 Перезваниваю, {asked}. Итог придёт заметкой после звонка." if status == "placed"
                 else f"📞 Перезвон не сделан ({asked}): {why}. Позвоните сами или `/call {c['campaign']}`.")
        log.info("callback %s conversation=%s %s: %s", key, conv_id, status, str(why)[:60])


# ---------------------------------------------------------------- the operator's buttons
# A Chatwoot macro (bootstrap.py operator) writes one of these as a private note in a person's conversation; the
# answer is a private note too, so the conversation keeps who set what and when.
ROLE_KEYS = {"chairman": "CHAIRMAN", "председатель": "CHAIRMAN", "council": "COUNCIL", "совет": "COUNCIL",
             "uk": "UK", "ук": "UK", "owner": "OWNER", "собственник": "OWNER", "tenant": "TENANT",
             "арендатор": "TENANT", "resident": "RESIDENT", "жилец": "RESIDENT"}
# Read by Chatwoot on every WhatsApp call (patch chatwoot-whatsapp-voice-agent): the list values of the attribute.
CALL_POLICY_ATTR = "salesbot_call_policy"
CALL_POLICIES = {"agent": "Агент", "агент": "Агент", "operator": "Оператор", "оператор": "Оператор",
                 "reject": "Отклонять", "отклонять": "Отклонять", "default": None, "сброс": None}
# Inboxes whose calls the voice agent takes when the contact has no policy (Chatwoot's WHATSAPP_VOICE_AGENT_INBOXES).
CALL_AGENT_INBOXES = {s.strip() for s in E("CALL_AGENT_INBOXES", "").split(",") if s.strip()}


def button_command(p):
    """/role KEY, /tester on|off, /calls agent|operator|reject|default in a private note of a person's (not a
    group's) conversation. Returns a status; the operator reads the answer in a note."""
    conv = p.get("conversation") or {}
    conv_id = conv.get("id")
    m = re.match(r"^\s*/(role|tester|calls)(?:\s+(\S+))?\s*$", p.get("content") or "", re.I)
    if not m or not conv_id:
        return "ignored"
    cmd, arg = m.group(1).lower(), (m.group(2) or "").lower()
    if conv.get("group_type") == "group":
        note(conv_id, f"/{cmd} работает в личном диалоге с человеком, не в группе.")
        return "refused:group"
    contact = (conv.get("meta") or {}).get("sender") or {}
    contact_id = contact.get("id") or (conv.get("contact_inbox") or {}).get("contact_id")
    if not contact_id:
        note(conv_id, "В этом диалоге нет контакта.")
        return "refused"
    if cmd == "role":
        status = set_role(conv, contact, contact_id, arg, (p.get("sender") or {}).get("name") or "оператор", p.get("id"))
    elif cmd == "tester":
        status = set_tester(conv_id, contact_id, arg)
    else:
        status = set_call_policy(conv, contact_id, arg)
    log.info("operator /%s %s conversation=%s contact=%s: %s", cmd, arg, conv_id, contact_id, status)
    return status


def set_role(conv, contact, contact_id, arg, by, message_id):
    """The operator's role for the person: kept like a stated one (attribute, next step, card), but the person's
    later words do not replace it (dialog/extract.py merge)."""
    role = ROLE_KEYS.get(arg)
    if not role:
        note(conv["id"], "👤 Роль: " + ", ".join(f"`/role {k}`" for k in ROLE_KEYS if k.isascii()) + ".")
        return "refused"
    if opted_out(contact_id):
        note(conv["id"], "👤 Человек написал «стоп»: о нём ничего не храним.")
        return "refused"
    known = load_profile(contact_id)
    profile = {**known, "role": {"value": role, "quote": "", "message_id": None, "source": "operator", "by": by[:60]}}
    info = {"inbox_id": conv.get("inbox_id"), "name": contact.get("name"), "phone": contact.get("phone_number")}
    store_profile(contact_id, conv["id"], known, profile, ["role"], info, f"role:{message_id}",
                  f"Роль выставил оператор: {by[:60]}")
    note(conv["id"], f"👤 Роль: {dialogx.ROLE_LABEL[role]}. Выставил оператор, слова человека её не поменяют; "
                     "другая роль: другой макрос «👤 Роль».")
    return "role"


def set_tester(conv_id, contact_id, arg):
    on = {"": True, "on": True, "да": True, "off": False, "нет": False}.get(arg)
    if on is None:
        note(conv_id, "🧪 `/tester on` (допустить к тестам) или `/tester off` (убрать).")
        return "refused"
    st, _ = cw("PATCH", f"/contacts/{contact_id}", {"custom_attributes": {TESTER_ATTR: on}})
    if st >= 300:
        note(conv_id, f"🧪 Не получилось (Chatwoot HTTP {st}), попробуйте ещё раз.")
        return "failed"
    if on:
        x("INSERT OR IGNORE INTO testers (contact_id, at) VALUES (?,?)", (contact_id, time.time()))
    else:
        x("DELETE FROM testers WHERE contact_id=?", (contact_id,))
    note(conv_id, "🧪 Допущен к тестам: продавец отвечает ему в личке, кнопки «📞 Позвонить» работают." if on else
         "🧪 Убран из тестов: продавец ему не отвечает, звонить ему нельзя.")
    return "tester"


def call_policy_text(value, inbox_id):
    if value == "Агент":
        return "отвечает голосовой агент (видеозвонки звонят у оператора)"
    if value == "Оператор":
        return "звонят у оператора, агент не берёт"
    if value == "Отклонять":
        return "отклоняются сразу"
    return "как у номера: " + ("отвечает голосовой агент" if str(inbox_id) in CALL_AGENT_INBOXES
                               else "звонят у оператора, агент не берёт")


def set_call_policy(conv, contact_id, arg):
    """Who answers the person's WhatsApp calls: Chatwoot reads the attribute on every call."""
    if arg not in CALL_POLICIES:
        note(conv["id"], "☎️ `/calls agent` (отвечает голосовой агент), `/calls operator` (звонят у оператора), "
                         "`/calls reject` (отклонять), `/calls default` (как у номера).")
        return "refused"
    value = CALL_POLICIES[arg]
    if value:
        st, _ = cw("PATCH", f"/contacts/{contact_id}", {"custom_attributes": {CALL_POLICY_ATTR: value}})
    else:
        st, _ = cw("POST", f"/contacts/{contact_id}/destroy_custom_attributes", {"custom_attributes": [CALL_POLICY_ATTR]})
    if st >= 300:
        note(conv["id"], f"☎️ Не получилось (Chatwoot HTTP {st}), попробуйте ещё раз.")
        return "failed"
    note(conv["id"], f"☎️ Звонки этого человека в WhatsApp: {call_policy_text(value, conv.get('inbox_id'))}.")
    return "calls"


# ---------------------------------------------------------------- webhook intake

def _ts(v):
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return time.time()


_marked = set()


def _spawn(fn, *args):
    threading.Thread(target=fn, args=args, daemon=True).start()


def llm(path, body):
    return _http("POST", f"{LLM_URL}{path}", body, {"Authorization": f"Bearer {LLM_KEY}"}, timeout=60)


FAQ = faqmod.Faq(q=lambda *a: q(*a), x=lambda *a: x(*a), llm=lambda *a: llm(*a), cw=lambda *a: cw(*a),
                 catalog_path=CATALOG_PATH, catalog_roots=[r for s in CATALOG.values() for r in s["roots"]], log=log)
_faq_busy = set()


def answer_in_group(row):
    _faq_busy.add(row["id"])
    try:
        FAQ.handle(row)
    except Exception as e:  # an unanswered question is fine; the need path still sees the message
        log.warning("faq message=%s: %s", row["id"], str(e)[:200])
    finally:
        _faq_busy.discard(row["id"])


_me = []


def my_user_id():
    """The Chatwoot user of CW_API_TOKEN: its public messages in a group are this service's answers."""
    if not _me:
        st, b = _http("GET", f"{CW_URL}/api/v1/profile", headers={"api_access_token": CW_TOKEN})
        _me.append((b or {}).get("id") if st == 200 and isinstance(b, dict) else None)
    return _me[0]


def reply_chain(conv_id, message_id, depth=6, pages=4):
    """The thread a reply belongs to, oldest first: [{"id", "ours", "text"}], following in_reply_to from
    message_id up to `depth` messages, within the group's last pages * 20 messages."""
    by_id, before = {}, None
    for _ in range(pages):
        st, b = cw("GET", f"/conversations/{conv_id}/messages" + (f"?before={before}" if before else ""))
        page = (b or {}).get("payload") or [] if st == 200 and isinstance(b, dict) else []
        by_id.update({m["id"]: m for m in page})
        if message_id in by_id or len(page) < 20:
            break
        before = min(m["id"] for m in page)
    chain, cur = [], message_id
    while cur in by_id and len(chain) < depth:
        m = by_id[cur]
        sender = m.get("sender") or {}
        chain.append({"id": cur, "ours": m.get("message_type") == 1 and not m.get("private")
                                         and sender.get("type") == "user" and sender.get("id") == my_user_id(),
                      "text": (m.get("content") or "").strip()})
        cur = quoted_id(m)
    return list(reversed(chain))


def answer_in_thread(row, reply_to):
    """A reply in the group: to our message (directly or further down our thread) -> continue the thread; to
    anyone else's -> the usual question path."""
    _faq_busy.add(row["id"])
    try:
        chain = reply_chain(row["conv_id"], reply_to)
        if chain and chain[-1]["ours"]:
            FAQ.thread(row, [("Помощник e-KNOT" if m["ours"] else "Жилец", m["text"]) for m in chain if m["text"]]
                       + [("Жилец", row["text"])])
        elif FAQ.wants(row):
            FAQ.handle(row)
    except Exception as e:
        log.warning("faq thread message=%s: %s", row["id"], str(e)[:200])
    finally:
        _faq_busy.discard(row["id"])


def learn_from_reply(row, quoted_id):
    question = q("SELECT * FROM messages WHERE id=? AND conv_id=?", (quoted_id, row["conv_id"]))
    try:
        FAQ.learn(row, dict(question[0]) if question else None)
    except Exception as e:
        log.warning("faq learn message=%s: %s", row["id"], str(e)[:200])


def quoted_id(p):
    """The Chatwoot id of the message this one replies to (WhatsApp "reply"), if any."""
    attrs = p.get("content_attributes") or {}
    if isinstance(attrs, str):
        try:
            attrs = json.loads(attrs)
        except ValueError:
            return None
    v = attrs.get("in_reply_to") if isinstance(attrs, dict) else None
    return int(v) if str(v or "").isdigit() else None


def answered_in_group(message_id):
    return message_id in _faq_busy or bool(q(
        "SELECT 1 FROM group_answers WHERE message_id=? AND source IN ('cache','model','thread')", (message_id,)))


def mark_tester(contact_id):
    st, _ = cw("PATCH", f"/contacts/{contact_id}", {"custom_attributes": {TESTER_ATTR: True}})
    if st >= 300:
        _marked.discard(contact_id)
    log.info("tester contact=%s HTTP %s", contact_id, st)


# ---------------------------------------------------------------- level 1 of the dialog core (dialog/extract.py)

_dialog_due = {}  # conv_id -> (due unix time, {contact_id, inbox_id, name, phone, tries})
_dialog_lock = threading.Lock()


def dialog_wanted(sender, opted_out):
    if DIALOG_EXTRACT == "off" or opted_out:
        return False
    return DIALOG_EXTRACT == "all" or bool((sender.get("custom_attributes") or {}).get(TESTER_ATTR))


def schedule_dialog(conv_id, info, delay=None, retry=False):
    """(Re)start the conversation's quiet timer: the dialog is read once the person paused. A retry never pushes
    back a read that a newer message already scheduled."""
    with _dialog_lock:
        if not (retry and conv_id in _dialog_due):
            _dialog_due[conv_id] = (time.time() + (DIALOG_DEBOUNCE if delay is None else delay), info)


def due_dialogs(now=None):
    now = time.time() if now is None else now
    with _dialog_lock:
        due = [(c, info) for c, (at, info) in _dialog_due.items() if at <= now]
        for c, _ in due:
            del _dialog_due[c]
    return due


def load_profile(contact_id):
    r = q("SELECT data FROM profiles WHERE contact_id=?", (contact_id,))
    return json.loads(r[0]["data"]) if r else {}


def llm_json(system, user, schema, model=None):
    st, b = _http("POST", f"{LLM_URL}/chat/completions", {
        "model": model or LLM_MODEL, "temperature": 0,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "response_format": {"type": "json_schema", "json_schema": {"name": "profile", "schema": schema, "strict": True}},
    }, {"Authorization": f"Bearer {LLM_KEY}"}, timeout=60)
    if st != 200:
        raise RuntimeError(f"LLM HTTP {st}: {str(b)[:200]}")
    return b["choices"][0]["message"]["content"] or "{}"


def opted_out(contact_id):
    return bool(q("SELECT 1 FROM optout WHERE contact_id=?", (contact_id,)))


def process_dialog(conv_id, info, call=None):
    """Read the person's new private messages, extract what they said about themselves, keep what code accepts.
    Returns the changed fields. Only the person's messages after the last read one are new; the rest is context."""
    contact_id = info["contact_id"]
    if opted_out(contact_id):
        return []
    st, b = cw("GET", f"/conversations/{conv_id}/messages")
    if st != 200 or not isinstance(b, dict):
        raise RuntimeError(f"messages HTTP {st}")
    rows = b.get("payload") or []
    turns = dialogx.from_chatwoot(rows)
    seen = q("SELECT last_id FROM dialog_seen WHERE conv_id=?", (conv_id,))
    since = seen[0]["last_id"] if seen else 0
    tries = info.get("audio_tries", 0)
    if dialogx.unheard_audio(rows, since) and tries < AUDIO_TRIES:
        # a voice note is read once agents has transcribed it (about 2-5 s): marking it seen now would lose it
        schedule_dialog(conv_id, {**info, "audio_tries": tries + 1}, delay=AUDIO_RETRY, retry=True)
        return []
    spoken_only = {m["id"] for m in rows if m.get("message_type") == 0 and not (m.get("content") or "").strip()}
    if any(t["id"] in spoken_only and is_stop(t["text"]) for t in dialogx.new_person_turns(turns, since)):
        _spawn(opt_out, contact_id, conv_id, True)  # «стоп» said in a voice note: the text path never saw it
        return []
    new = dialogx.new_person_turns(turns, since)
    if not new:
        return []
    if KB_PREFETCH and AGENTS_KEY:
        _spawn(prefetch_kb, conv_id, kb_query(turns, new))  # in parallel with the facts: both before the window ends
    known, profile, changed = load_profile(contact_id), {}, []
    if dialogx.worth_asking(turns, since):
        profile, changed = dialogx.extract(turns, since, known, call or llm_json)
    x("INSERT INTO dialog_seen (conv_id, last_id) VALUES (?,?) ON CONFLICT(conv_id) DO UPDATE SET last_id=excluded.last_id",
      (conv_id, new[-1]["id"]))
    if opted_out(contact_id):  # «стоп» may have come during the model call
        return []
    if not changed:
        write_next(conv_id, known)  # the first message of a chat the person opened: the step is still news
        return []
    st = store_profile(contact_id, conv_id, known, profile, changed, info, f"{conv_id}:{new[-1]['id']}")
    log.info("profile contact=%s conversation=%s changed=%s stage=%s attribute HTTP %s", contact_id, conv_id,
             ",".join(changed), dialog_stages.stage(profile), st)
    return changed


def store_profile(contact_id, conv_id, known, profile, changed, info, once, note_text=None):
    """Keep a changed profile: the table, the contact attribute the seller and the operator read, the next step, the
    card (profile.updated) and the stage events. Returns the attribute's HTTP status."""
    x("INSERT OR REPLACE INTO profiles (contact_id, data, updated_at) VALUES (?,?,?)",
      (contact_id, json.dumps(profile, ensure_ascii=False), time.time()))
    line = dialogx.summary(profile)
    st, _ = cw("PATCH", f"/contacts/{contact_id}", {"custom_attributes": {PROFILE_ATTR: line}})
    write_next(conv_id, profile, stamp=st < 300)
    value = lambda f: (profile.get(f) or {}).get("value")
    emit("profile.updated", contact_id, {
        "profile": line, "changed": changed, "role": value("role"), "stated_house": value("house"),
        "apartments": value("apartments"), "quotes": {f: profile[f]["quote"] for f in changed if profile[f].get("quote")},
        "cw_conversation_id": conv_id, **({"note": note_text} if note_text else {}), **channel_of(info.get("inbox_id"))},
        name=info.get("name"), phone=info.get("phone"), once=f"profile:{once}")
    # Level 2 (dialog/stages.py): the stage of the sale follows from the facts; becoming qualified moves the card
    offer = q("SELECT service FROM needs WHERE offer_conv_id=? ORDER BY id DESC LIMIT 1", (conv_id,))
    service = offer[0]["service"] if offer else None
    for typ in dialog_stages.events(known, profile):
        emit(typ, contact_id, {"profile": line, "stage": dialog_stages.stage(profile), "role": value("role"),
                               "service": service, "service_name": service_name(service) if service else None,
                               "cw_conversation_id": conv_id, **channel_of(info.get("inbox_id"))},
             name=info.get("name"), phone=info.get("phone"), once=f"{typ}:{contact_id}:{conv_id}")
    return st


# ---------------------------------------------------------------- level 4: the seller's reply checked in code

SUMS = None  # sums of money the catalog and the knowledge pages print (dialog/check.py)
KB_DIR = E("KB_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "kb"))  # /app/kb: kb/pages


def catalog_sums():
    global SUMS
    if SUMS is None:
        texts = [open(CATALOG_PATH, encoding="utf-8").read()]
        if os.path.isdir(KB_DIR):
            texts += [open(os.path.join(KB_DIR, f), encoding="utf-8").read() for f in sorted(os.listdir(KB_DIR))
                      if f.endswith(".md")]
        SUMS = dialog_check.allowed_sums(*texts) | dialog_tariff.sums()
    return SUMS


def review_reply(conv_id, message_id, text, contact):
    """One public reply of the seller in a private chat: the rules of dialog/check.py; what breaks them goes to the
    operator as a private note and into reply_checks for the report."""
    cid = contact.get("id")
    profile = load_profile(cid) if cid else {}
    stage = dialog_stages.stage(profile) if dialog_wanted(contact, False) else None
    issues = dialog_check.check(text, catalog_sums(), stage)
    if issues and any(c in ("price", "handoff") for c, _ in issues):
        # the person's own figures and their request for a human are theirs: read what they wrote
        st, b = cw("GET", f"/conversations/{conv_id}/messages")
        rows = (b or {}).get("payload") or [] if isinstance(b, dict) else []
        said = "\n".join(dialogx.message_text(m) for m in rows if m.get("message_type") == 0 and not m.get("private"))
        issues = dialog_check.check(text, catalog_sums(), stage, person_text=said[-3000:])
    x("INSERT OR REPLACE INTO reply_checks (message_id, conv_id, at, codes) VALUES (?,?,?,?)",
      (message_id or 0, conv_id, time.time(), ",".join(c for c, _ in issues)))
    if issues:
        note(conv_id, dialog_check.note(issues))
        log.warning("reply check conversation=%s message=%s: %s", conv_id, message_id, ",".join(c for c, _ in issues))
    return issues


def person_said(conv_id):
    """The person's public messages of a private chat, newest last (for their own figures)."""
    st, b = cw("GET", f"/conversations/{conv_id}/messages")
    rows = (b or {}).get("payload") or [] if isinstance(b, dict) else []
    return "\n".join(dialogx.message_text(m) for m in rows if m.get("message_type") == 0 and not m.get("private"))


def guardrail(req):
    """agents' external check (vendor docs/guardrails-external.md), before a reply is delivered: the reply with the
    parts that break dialog/check.py cut out, or allow. Never a block. Fast path: no Chatwoot call for a clean reply."""
    cand = req.get("candidate") or {}
    text = cand.get("text") or ""
    answer = {"candidateId": req.get("candidateId"), "decision": "allow"}
    if not text.strip():
        return answer
    tools = "\n".join(str(t.get("result") or "") for t in req.get("toolCalls") or [])
    sums = catalog_sums() | dialog_check.allowed_sums(tools)
    person = req.get("customerMessage") or ""
    decision, fixed, issues = dialog_check.guard(text, sums, person)
    conv_id = req.get("chatwootConversationId")
    if decision == "replace" and conv_id and any(c == "price" for c, _ in issues):
        st, c = cw("GET", f"/conversations/{conv_id}")
        contact = ((c or {}).get("meta") or {}).get("sender") or {} if isinstance(c, dict) else {}
        stage = (dialog_stages.stage(load_profile(contact["id"]))
                 if contact.get("id") and dialog_wanted(contact, False) else None)
        decision, fixed, issues = dialog_check.guard(text, sums, person + "\n" + person_said(conv_id)[-3000:], stage)
    if decision == "replace":
        x("INSERT INTO guard_fixes (conv_id, at, codes) VALUES (?,?,?)",
          (conv_id, time.time(), ",".join(c for c, _ in issues)))
        log.warning("guardrail conversation=%s: replaced (%s)", conv_id, ",".join(c for c, _ in issues))
        answer.update(decision="replace", text=fixed,
                      reason="group-watcher: " + "; ".join(dialog_check.LABELS[c] for c, _ in issues))
    return answer


_next_written = {}  # conv_id -> the salesbot_next value this process last wrote


_kb_base = {}


def kb_query(turns, new):
    """What to search for: the person's new messages; a short one («80», «да») with the question it answers."""
    q = " ".join(t["text"] for t in new)[-600:]
    if len(q) < 25:
        q = (dialogx.asked_before(turns, new[0]["id"])[-300:] + " " + q).strip()
    return q


def kb_passages(hits, query):
    """agents search hits -> the values of KB_ATTRS: the query, then whole passages, best first, packed into
    len(KB_ATTRS) values of at most KB_PART characters (a passage that fits nowhere is left out, never cut)."""
    head, values, seen, n = f"По реплике «{query[:120]}»:", [], set(), 0
    values = [head]
    for h in hits:
        text = re.sub(r"\s+", " ", h.get("content") or "").strip()[:KB_PART - 60]
        if not text or text in seen or n >= KB_HITS:
            continue
        seen.add(text)
        part = f"[{n + 1}] {(h.get('documentTitle') or '')[:50]}: {text}"
        if len(values[-1]) + 1 + len(part) <= KB_PART:
            values[-1] += " " + part
        elif len(values) < len(KB_ATTRS):
            values.append("(продолжение) " + part)
        else:
            continue
        n += 1
    if n == 0:
        values = [f"{head} в базе знаний ничего не найдено"]
    return values + [""] * (len(KB_ATTRS) - len(values))


def seller_kb_id():
    if "id" not in _kb_base:
        st, b = _http("GET", AGENTS_URL + "/v1/knowledge/bases", None,
                      {"Authorization": f"Bearer {AGENTS_KEY}", "Accept": "application/json"}, timeout=10)
        rows = next((v for v in b.values() if isinstance(v, list)), []) if isinstance(b, dict) else (b or [])
        found = next((str(r["id"]) for r in rows if isinstance(r, dict) and r.get("name") == SELLER_KB_NAME), None)
        if st != 200 or not found:
            raise RuntimeError(f"knowledge base {SELLER_KB_NAME!r}: HTTP {st}")
        _kb_base["id"] = found
    return _kb_base["id"]


def prefetch_kb(conv_id, query):
    """Search the seller's knowledge base for the person's last message and put the passages in KB_ATTR. Any failure
    leaves the seller to search by itself, as before."""
    t = time.time()
    try:
        st, b = _http("POST", AGENTS_URL + "/v1/knowledge/search",
                      {"query": query, "knowledgeBaseIds": [seller_kb_id()], "limit": KB_HITS + 2},
                      {"Authorization": f"Bearer {AGENTS_KEY}", "Accept": "application/json"}, timeout=5)
        if st != 200 or not isinstance(b, dict):
            raise RuntimeError(f"search HTTP {st}")
        values = kb_passages(b.get("hits") or [], query)
        st, r = cw("POST", f"/conversations/{conv_id}/custom_attributes",
                   {"custom_attributes": dict(zip(KB_ATTRS, values)), "merge": True})
        log.info("kb conversation=%s %s hits, %s chars in %.2f s, attribute HTTP %s%s", conv_id,
                 len(b.get("hits") or []), sum(map(len, values)), time.time() - t, st,
                 "" if st < 300 else f" {str(r)[:120]}")
    except Exception as e:
        log.warning("kb conversation=%s: %s", conv_id, str(e)[:160])


def write_next(conv_id, profile, stamp=False):
    """Level 3: the next step of the sale (dialog/policy.py) into the conversation attribute the seller reads, with
    the profile stamp when the contact attribute changed. A change of a conversation attribute sends
    conversation_updated to the seller, so it sees both before its window closes. Written only when it changes."""
    nxt = dialog_policy.attribute(profile)
    attrs = {PROFILE_STAMP_ATTR: int(time.time())} if stamp else {}
    if _next_written.get(conv_id) != nxt:
        attrs[NEXT_ATTR] = nxt
    if not attrs:
        return None
    st, _ = cw("POST", f"/conversations/{conv_id}/custom_attributes", {"custom_attributes": attrs, "merge": True})
    if st < 300:
        _next_written[conv_id] = nxt
    else:
        log.warning("next step / stamp conversation=%s HTTP %s", conv_id, st)
    return st


def forget_profile(contact_id):
    """The person's stated facts and their portrait: gone on «стоп» (the card's notes go with the optout event)."""
    x("DELETE FROM profiles WHERE contact_id=?", (contact_id,))
    x("DELETE FROM portraits WHERE contact_id=?", (contact_id,))
    st, _ = cw("POST", f"/contacts/{contact_id}/destroy_custom_attributes",
               {"custom_attributes": [PROFILE_ATTR, PORTRAIT_ATTR]})
    return st


# ---------------------------------------------------------------- portrait and buyer rating (portrait.py)

def portrait_due(now=None):
    """Contacts whose portrait is due, most new messages first: new group messages since their portrait (or new
    needs or stated facts), not read in the last PORTRAIT_MIN_HOURS, not opted out; testers only unless PORTRAIT=all.
    A first portrait waits for PORTRAIT_MIN_MESSAGES group messages."""
    now = now or time.time()
    rows = q("""SELECT m.contact_id AS cid, COUNT(*) AS n, MAX(m.id) AS last, p.seen_msg AS seen, p.updated_at AS at,
                       (SELECT MAX(found_at) FROM needs WHERE contact_id = m.contact_id) AS need_at,
                       (SELECT updated_at FROM profiles WHERE contact_id = m.contact_id) AS facts_at
                FROM messages m LEFT JOIN portraits p ON p.contact_id = m.contact_id
                WHERE m.contact_id NOT IN (SELECT contact_id FROM optout) GROUP BY m.contact_id""")
    due = []
    for r in rows:
        if portraitmod.MODE == "testers" and not q("SELECT 1 FROM testers WHERE contact_id=?", (r["cid"],)):
            continue
        if r["at"] is None:
            if r["n"] >= portraitmod.MIN_MESSAGES:
                due.append((r["n"], r["cid"]))
            continue
        if now - r["at"] < portraitmod.MIN_HOURS * 3600:
            continue
        new = q("SELECT COUNT(*) AS n FROM messages WHERE contact_id=? AND id>?", (r["cid"], r["seen"]))[0]["n"]
        if new or (r["need_at"] or 0) > r["at"] or (r["facts_at"] or 0) > r["at"]:
            due.append((new, r["cid"]))
    return [cid for _, cid in sorted(due, reverse=True)]


def dm_lines(contact_id, offer_convs):
    """(the person's last lines in their private chats, whether they wrote in a chat where we sent an offer)."""
    st, b = cw("GET", f"/contacts/{contact_id}/conversations")
    convs = [c for c in ((b or {}).get("payload") or [] if st == 200 and isinstance(b, dict) else [])
             if c.get("group_type") != "group"]
    lines, replied = [], False
    for c in sorted(convs, key=lambda c: -(c.get("last_activity_at") or 0))[:3]:
        st, m = cw("GET", f"/conversations/{c['id']}/messages")
        rows = (m or {}).get("payload") or [] if st == 200 and isinstance(m, dict) else []
        said = [dialogx.message_text(r) for r in rows if r.get("message_type") == 0 and not r.get("private")]
        said = [t for t in said if t.strip()]
        replied = replied or (bool(said) and c["id"] in offer_convs)
        lines += said
    return lines[-20:], replied


def build_portrait(contact_id, write=True, call=None):
    """Read what is new about the person, update their portrait and rating. Returns (portrait, score, tier, why)
    or None (opted out, nothing to read)."""
    if opted_out(contact_id):
        return None
    row = q("SELECT data, seen_msg, tier FROM portraits WHERE contact_id=?", (contact_id,))
    prev, seen = (json.loads(row[0]["data"]), row[0]["seen_msg"]) if row else (None, 0)
    was_hot = bool(row) and row[0]["tier"] == "HOT"
    msgs = list(reversed(q("SELECT id, text, group_name, created_at, author FROM messages WHERE contact_id=? AND id>? "
                           "ORDER BY id DESC LIMIT 60", (contact_id, seen))))
    needs = q("SELECT service, quote, message_at, offer_conv_id FROM needs WHERE contact_id=? ORDER BY id DESC LIMIT 10",
              (contact_id,))
    profile = load_profile(contact_id)
    lines, replied = dm_lines(contact_id, {n["offer_conv_id"] for n in needs if n["offer_conv_id"]})
    if not (prev or msgs or lines):
        return None
    cat = list(CATALOG.values())
    ids = [s["id"] for s in cat]
    system = portraitmod.PROMPT.format(catalog="\n".join(f"- {s['id']}: {s['name']}. {s.get('what', '')[:200]}"
                                                          for s in cat))
    user = portraitmod.build_input(prev, [dict(m) for m in msgs], lines, dialogx.summary(profile) if profile else "",
                                   [dict(n) for n in needs])
    raw = (call or llm_json)(system, user, portraitmod.llm_schema(ids), portraitmod.MODEL or None)
    p = portraitmod.normalize(json.loads(raw), set(ids))
    value = lambda f: (profile.get(f) or {}).get("value")
    now = time.time()
    sig = {"opted_out": opted_out(contact_id), "stated_role": value("role"), "guessed_role": p["role_guess"],
           "needs": len(needs), "recent_need": any(n["message_at"] > now - 14 * 86400 for n in needs),
           "interests": len(p["interests"]), "replied": replied, "house": bool(value("house")),
           "apartments": bool(value("apartments")), "organizes": "ORGANIZES" in p["activity"],
           "conflict": p["stance"] == "CONFLICT"}
    score, tier, why = portraitmod.rating(sig)
    if write and not opted_out(contact_id):  # «стоп» may have come during the model call
        last = max([m["id"] for m in msgs] + [seen])
        x("INSERT OR REPLACE INTO portraits (contact_id, data, score, tier, why, seen_msg, updated_at, prior) "
          "VALUES (?,?,?,?,?,?,?,?)", (contact_id, json.dumps(p, ensure_ascii=False), score, tier,
                                       json.dumps(why, ensure_ascii=False), last, now, portraitmod.prior(sig)))
        text = portraitmod.line(p, score, tier, why)
        st, _ = cw("PATCH", f"/contacts/{contact_id}", {"custom_attributes": {PORTRAIT_ATTR: text}})
        if st >= 300:
            log.warning("portrait contact=%s: attribute HTTP %s", contact_id, st)
        author = next((m["author"] for m in reversed(msgs) if m["author"]), None)
        emit("portrait.updated", contact_id, {
            "score": score, "tier": tier, "why": why, "line": text, "role_guess": p["role_guess"],
            "markdown": portraitmod.markdown(p, score, tier, why, cat)}, name=author)
        log.info("portrait contact=%s score=%s tier=%s", contact_id, score, tier)
        if tier == "HOT" and not was_hot and hintsmod.OPERATOR_CONVS:
            conv = max((n["offer_conv_id"] for n in needs if n["offer_conv_id"]), default=None)
            _spawn(send_hint, "hot", contact_id, conv, author, p.get("summary", ""), True, False)
    return p, score, tier, why


# ---------------------------------------------------------------- hints for the operator (hints.py)

HINT_THROTTLE = hintsmod.Throttle()


def chat_turns(rows):
    """[(who, text)] of a private chat's public messages, oldest first."""
    out = []
    for m in sorted(rows, key=lambda m: m.get("id") or 0):
        if m.get("private") or m.get("message_type") not in (0, 1):
            continue
        t = dialogx.message_text(m).strip()
        if t:
            out.append(("Жилец" if m["message_type"] == 0 else "e-KNOT", t))
    return out


def hints_allowed(contact_id):
    if hintsmod.MODE == "off":
        return False
    return hintsmod.MODE == "all" or bool(q("SELECT 1 FROM testers WHERE contact_id=?", (contact_id,)))


def make_hint(trigger, contact_id, conv_id=None, who=None, extra="", call=None):
    """(hint, what the check cut, (score, tier) or None) for this person now."""
    rows, next_step = [], ""
    if conv_id:
        st, b = cw("GET", f"/conversations/{conv_id}/messages")
        rows = (b or {}).get("payload") or [] if st == 200 and isinstance(b, dict) else []
        st, c = cw("GET", f"/conversations/{conv_id}")
        next_step = ((c or {}).get("custom_attributes") or {}).get(NEXT_ATTR) or "" if st == 200 and isinstance(c, dict) \
            else ""
    turns = chat_turns(rows)
    profile = load_profile(contact_id)
    pr = q("SELECT data, score, tier, why FROM portraits WHERE contact_id=?", (contact_id,))
    pline = portraitmod.line(json.loads(pr[0]["data"]), pr[0]["score"], pr[0]["tier"], json.loads(pr[0]["why"])) \
        if pr else ""
    cat = list(CATALOG.values())
    system = hintsmod.PROMPT.format(catalog="\n".join(f"- {s['name']}: {s.get('what', '')[:300]}" for s in cat))
    user = hintsmod.build_input(trigger, who, pline, dialogx.summary(profile) if profile else "", next_step, turns,
                                extra)
    hint = hintsmod.parse((call or llm_json)(system, user, hintsmod.SCHEMA, hintsmod.MODEL))
    person_text = "\n".join(t for w, t in turns if w == "Жилец")
    hint, cut = hintsmod.checked(hint, dialog_check.guard, catalog_sums(), person_text,
                                 dialog_stages.stage(profile) if profile else None)
    return hint, cut, ((pr[0]["score"], pr[0]["tier"]) if pr else None)


def send_hint(trigger, contact_id, conv_id=None, who=None, extra="", to_operator=True, note_here=True, call=None):
    """Make the hint and deliver it: a private note in the chat and/or the operator's own chats. None if not sent."""
    if opted_out(contact_id) or hintsmod.MODE == "off" or (trigger != "ask" and not hints_allowed(contact_id)):
        return None
    if not (note_here and conv_id) and not (to_operator and hintsmod.OPERATOR_CONVS):
        return None
    if not HINT_THROTTLE.ok((conv_id or contact_id, trigger)):
        return None
    hint, cut, rated = make_hint(trigger, contact_id, conv_id, who, extra, call)
    if not hint["say"]:
        return None
    score, label = (rated[0], portraitmod.TIERS[rated[1]]) if rated else (None, None)
    if note_here and conv_id:
        note(conv_id, hintsmod.note_text(hint, trigger, score, label, cut))
    if to_operator and CW_PUBLIC:
        link = (f"{CW_PUBLIC}/app/accounts/{CW_ACCOUNT_ID}/conversations/{conv_id}" if conv_id else
                f"{CW_PUBLIC}/app/accounts/{CW_ACCOUNT_ID}/contacts/{contact_id}")
    else:
        link = ""
    if to_operator:
        for oc in hintsmod.OPERATOR_CONVS:  # a public message there reaches the operator's phone
            st, _ = cw("POST", f"/conversations/{oc}/messages",
                       {"content": hintsmod.dm_text(hint, trigger, who, link, score, label)})
            if st not in (200, 201):
                log.warning("hint to the operator's chat %s: HTTP %s", oc, st)
    x("INSERT INTO hints_sent (at, trigger, contact_id) VALUES (?,?,?)", (time.time(), trigger, contact_id))
    log.info("hint %s contact=%s conversation=%s", trigger, contact_id, conv_id)
    return hint


def portrait_tick():
    if portraitmod.MODE == "off":
        return []
    done = []
    for cid in portrait_due()[:portraitmod.PER_RUN]:
        try:
            if build_portrait(cid):
                done.append(cid)
        except Exception as e:  # the model or Chatwoot down: the next run tries again
            log.warning("portrait contact=%s: %s", cid, str(e)[:200])
    return done


# ---------------------------------------------------------------- a handed-off private chat nobody answers

_rescue_due = {}  # conv_id -> (due unix time, {contact_id, tester})


def schedule_rescue(conv_id, info):
    """The person wrote in a private chat the seller handed to a manager: look again after the wait. A newer
    message does not push the check back (the person is already waiting since the first one)."""
    with _dialog_lock:
        if conv_id not in _rescue_due:
            _rescue_due[conv_id] = (time.time() + (TESTER_HANDOFF_WAIT if info.get("tester") else HANDOFF_WAIT), info)


def due_rescues(now=None):
    now = time.time() if now is None else now
    with _dialog_lock:
        due = [(c, info) for c, (at, info) in _rescue_due.items() if at <= now]
        for c, _ in due:
            del _rescue_due[c]
    return due


def waiting_after_handoff(messages):
    """The person is waiting: their newest public message comes after the seller's last public reply, and no person
    (a manager, the offers user, an operator's phone) answered after the seller. Activity rows and notes do not count."""
    last_in, last_out = last_public(messages)
    if not last_out or last_in <= last_out["id"]:
        return False
    s = last_out.get("sender") or {}
    return s.get("type") == "agent_bot" and s.get("name") == SELLER_BOT


def last_public(messages):
    """(id of the person's newest public message or 0, our newest public message or None): notes and activity rows
    are not a conversation."""
    last_in, last_out = 0, None
    for m in sorted(messages, key=lambda m: m.get("id") or 0):
        if m.get("private") or m.get("message_type") not in (0, 1):
            continue
        if m["message_type"] == 0:
            last_in = m["id"]
        else:
            last_out = m
    return last_in, last_out


def agents(method, path):
    return _http(method, AGENTS_URL + path, {} if method == "POST" else None,
                 {"Authorization": f"Bearer {AGENTS_KEY}", "Accept": "application/json"}, timeout=90)


def agents_conversation(cw_conv_id):
    st, b = agents("GET", f"/v1/conversations?q={cw_conv_id}&limit=20")
    rows = next((v for v in b.values() if isinstance(v, list)), []) if isinstance(b, dict) else []
    return next((r["id"] for r in rows if r.get("chatwootConversationId") == cw_conv_id), None), st


def rescue(conv_id, info):
    """Give a handed-off private chat back to the seller when the person is still waiting for an answer."""
    st, c = cw("GET", f"/conversations/{conv_id}")
    if st != 200 or c.get("status") != "open":
        return "not_open"
    st, b = cw("GET", f"/conversations/{conv_id}/messages")
    if st != 200 or not waiting_after_handoff((b or {}).get("payload") or []):
        return "answered"
    if not AGENTS_KEY:  # without the agents API the seller answers the person's next message
        handback(conv_id)
        return "handback"
    aid, st = agents_conversation(conv_id)
    if not aid:
        log.warning("rescue conversation=%s: not found in agents (HTTP %s)", conv_id, st)
        handback(conv_id)
        return "handback"
    rst, rb = agents("POST", f"/v1/conversations/{aid}/return")
    est, eb = agents("POST", f"/v1/conversations/{aid}/reengage") if rst < 300 else (0, None)
    outcome = eb.get("outcome") if isinstance(eb, dict) else eb
    log.info("rescue conversation=%s return HTTP %s reengage HTTP %s %s", conv_id, rst,
             est, json.dumps(outcome, ensure_ascii=False)[:120])
    return "reengaged" if est and est < 300 else "failed"


def dialog_loop():
    while True:
        time.sleep(1)
        for conv_id, info in due_rescues():
            _spawn(rescue, conv_id, info)
        for conv_id, info in due_dialogs():
            try:
                process_dialog(conv_id, info)
            except Exception as e:  # Chatwoot or the model down: try again later, twice, then the next message does
                log.warning("dialog conversation=%s: %s", conv_id, str(e)[:200])
                if info.get("tries", 0) < 2:
                    schedule_dialog(conv_id, dict(info, tries=info.get("tries", 0) + 1), delay=60, retry=True)


def intake(p):
    """One Chatwoot message_created payload. Returns what was done, for tests and logs."""
    if p.get("event") != "message_created":
        return "ignored:event"
    conv = p.get("conversation") or {}
    sender = p.get("sender") or {}
    text = (p.get("content") or "").strip()
    if conv.get("id") in hintsmod.OPERATOR_CONVS:
        return "ignored:operator_chat"  # the operator's own chat with the bot: hints go there, nothing is read
    if p.get("private") and p.get("message_type") == "outgoing" and sender.get("type") == "user":
        if re.match(r"^\s*/call\b", text):
            threading.Thread(target=call_command, args=(p,), daemon=True).start()
            return "command"
        if re.match(r"^\s*/(role|tester|calls)\b", text, re.I):
            _spawn(button_command, p)  # the operator's macros (bootstrap.py operator) write these
            return "button"
        if re.match(r"^\s*/rate\b", text, re.I) and conv.get("id"):
            # The operator's rating of the analyst's last review here (analyst layer 2): orchestrator/review.py
            # parses it, pairs it with the judge's score and answers with a note.
            contact = ((conv.get("meta") or {}).get("sender") or {})
            emit("review.rated", contact.get("id") or (conv.get("contact_inbox") or {}).get("contact_id"),
                 {"cw_conversation_id": conv["id"], "text": text[:1000], "message_id": p.get("id"),
                  "rater_id": sender.get("id"), "rater": sender.get("name")},
                 name=contact.get("name"), phone=contact.get("phone_number"), once=f"rate:{p.get('id')}")
            return "rate"
        if re.match(r"^\s*/hint\b", text, re.I) and conv.get("id") and conv.get("group_type") != "group":
            contact = ((conv.get("meta") or {}).get("sender") or {})
            if contact.get("id"):
                _spawn(send_hint, "ask", contact["id"], conv["id"], contact.get("name"), "", False, True)
            return "hint"
        if text.startswith("/"):
            threading.Thread(target=operator_command, args=(text,), daemon=True).start()
            return "command"
        return "ignored:note"
    if (p.get("private") and sender.get("type") == "agent_bot" and conv.get("group_type") != "group"
            and conv.get("id") and sender.get("name") == SELLER_BOT):
        # The seller leaves a private note for the manager right before handoff_to_human (seller-prompt.md).
        contact = ((conv.get("meta") or {}).get("sender") or {})
        offer = q("SELECT service FROM needs WHERE offer_conv_id=? ORDER BY id DESC LIMIT 1", (conv["id"],))
        emit("lead.handoff", contact.get("id") or (conv.get("contact_inbox") or {}).get("contact_id"), {
            "note": text[:800], "cw_conversation_id": conv["id"], "inbox_id": conv.get("inbox_id"),
            "service": offer[0]["service"] if offer else None,
            "service_name": service_name(offer[0]["service"]) if offer else None, **channel_of(conv.get("inbox_id"))},
            name=contact.get("name"), phone=contact.get("phone_number"), once=f"handoff:{p.get('id')}")
        cid = contact.get("id") or (conv.get("contact_inbox") or {}).get("contact_id")
        if cid:
            x("INSERT OR IGNORE INTO handoffs (conv_id, contact_id, at) VALUES (?,?,?)", (conv["id"], cid, time.time()))
            _spawn(send_hint, "handoff", cid, conv["id"], contact.get("name"), f"Заметка продавца: {text[:300]}")
        return "lead"
    if (not p.get("private") and p.get("message_type") == "outgoing" and sender.get("type") == "agent_bot"
            and sender.get("name") == SELLER_BOT and conv.get("group_type") != "group" and conv.get("id") and text):
        contact = ((conv.get("meta") or {}).get("sender") or {})
        _spawn(review_reply, conv["id"], p.get("id"), text, contact)
        return "reply"
    if p.get("message_type") != "incoming" or not sender.get("id") or sender.get("type") not in (None, "contact"):
        return "ignored:not_incoming"
    if str(sender.get("identifier") or "").startswith("sim:"):
        _sim.add(sender["id"])
    group = conv.get("group_type") == "group"
    if is_stop(text):
        threading.Thread(target=opt_out, args=(sender["id"], conv.get("id"), not group), daemon=True).start()
        return "optout"
    if not group:
        if conv.get("id") and conv.get("status") == "open" and SELLER_BOT:
            schedule_rescue(conv["id"], {"contact_id": sender["id"],
                                         "tester": bool((sender.get("custom_attributes") or {}).get(TESTER_ATTR))})
        if conv.get("id") and dialog_wanted(sender, (sender.get("custom_attributes") or {}).get(OPTOUT_ATTR)
                                            or opted_out(sender["id"])):
            schedule_dialog(conv["id"], {"contact_id": sender["id"], "inbox_id": conv.get("inbox_id"),
                                         "name": sender.get("name"), "phone": sender.get("phone_number")})
        offer = q("SELECT service FROM needs WHERE offer_conv_id=? ORDER BY id DESC LIMIT 1", (conv.get("id"),))
        if offer:  # the first answer to our offer moves the card to REPLIED (once per conversation)
            emit("dm.replied", sender["id"], {"service": offer[0]["service"],
                                              "service_name": service_name(offer[0]["service"]),
                                              "text": text[:500], "cw_conversation_id": conv.get("id"),
                                              **channel_of(conv.get("inbox_id"))},
                 name=sender.get("name"), phone=sender.get("phone_number"), once=f"reply:{conv.get('id')}")
            return "ignored:individual:replied"
        return "ignored:individual"
    if WATCH_LABEL not in (conv.get("labels") or []):
        return "ignored:group_not_allowed"
    if (sender.get("custom_attributes") or {}).get(OPTOUT_ATTR) or q("SELECT 1 FROM optout WHERE contact_id=?",
                                                                       (sender["id"],)):
        return "ignored:optout"
    if not text:
        return "ignored:empty"
    group_name = (((conv.get("meta") or {}).get("sender") or {}).get("name"))
    x("INSERT OR IGNORE INTO messages (id, conv_id, inbox_id, group_name, contact_id, author, text, created_at) "
      "VALUES (?,?,?,?,?,?,?,?)", (p["id"], conv["id"], conv.get("inbox_id") or (p.get("inbox") or {}).get("id"),
                                   group_name, sender["id"], sender.get("name"), text[:2000], _ts(p.get("created_at"))))
    row = {"id": p["id"], "conv_id": conv["id"], "contact_id": sender["id"], "author": sender.get("name"),
           "text": text[:2000], "created_at": _ts(p.get("created_at"))}
    reply_to = quoted_id(p)
    if faqmod.FAQ_MODE == "auto" and reply_to:
        _spawn(learn_from_reply, row, reply_to)
    if reply_to and faqmod.FAQ_MODE == "auto":
        _spawn(answer_in_thread, row, reply_to)
    elif FAQ.wants(row):
        _spawn(answer_in_group, row)
    # The tester policy (30-min cooldown, 08-23) follows the contact's current attribute: cleared, or
    # AUTO_TESTERS switched off, the person is a resident again from their next message.
    if (sender.get("custom_attributes") or {}).get(TESTER_ATTR) or AUTO_TESTERS:
        x("INSERT OR IGNORE INTO testers (contact_id, at) VALUES (?,?)", (sender["id"], time.time()))
    else:
        x("DELETE FROM testers WHERE contact_id=?", (sender["id"],))
    if (AUTO_TESTERS and sender["id"] not in _marked
            and not (sender.get("custom_attributes") or {}).get(TESTER_ATTR)):
        _marked.add(sender["id"])
        _spawn(mark_tester, sender["id"])
    return "stored"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _reply(self, code, body=b"{}"):
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/healthz":
            return self._reply(200, b'{"ok":true}')
        if self.path == "/stats":
            return self._reply(200, json.dumps(stats(), ensure_ascii=False).encode())
        self._reply(404)

    def do_POST(self):
        if self.path == "/guardrail":  # agents, before a seller reply is delivered; no side effect but a counter
            raw = self.rfile.read(min(int(self.headers.get("Content-Length") or 0), 2_000_000))
            try:
                answer = guardrail(json.loads(raw))
            except Exception:
                log.exception("guardrail failed")  # agents' onFailure: pass delivers the reply unchecked
                return self._reply(500)
            return self._reply(200, json.dumps(answer, ensure_ascii=False).encode())
        if self.path != "/chatwoot":
            return self._reply(404)
        raw = self.rfile.read(min(int(self.headers.get("Content-Length") or 0), 2_000_000))
        if not verify_signature(WEBHOOK_SECRET, self.headers.get("X-Chatwoot-Timestamp", ""),
                                self.headers.get("X-Chatwoot-Signature", ""), raw):
            log.warning("webhook: bad signature")
            return self._reply(401)
        try:
            result = intake(json.loads(raw))
        except Exception:  # never echo payloads into logs: they hold residents' text
            log.exception("webhook: intake failed")
            return self._reply(200)
        if result != "ignored:not_incoming":
            log.info("webhook: %s", result)
        self._reply(200)


# ---------------------------------------------------------------- batch loop

def process_group(conv_id):
    new = q("SELECT * FROM messages WHERE conv_id=? AND state='new' ORDER BY id LIMIT ?", (conv_id, BATCH_MAX))
    if not new:
        return
    ids = [r["id"] for r in new]
    candidates = [r for r in new if prefilter(r["text"])]
    needs = []
    if candidates:
        context = q("SELECT * FROM messages WHERE conv_id=? AND id<? ORDER BY id DESC LIMIT ?",
                    (conv_id, ids[0], CONTEXT_MESSAGES))[::-1]
        needs = classify(context, new)  # all new messages go in: a reply may only make sense next to a candidate
        log.info("group=%s batch=%s candidates=%s needs=%s", conv_id, len(new), len(candidates), len(needs))
    by_id = {r["id"]: r for r in new}
    for n in needs:
        r = by_id[n["message_id"]]
        if answered_in_group(r["id"]):  # the group already has the answer; a private offer on top is pushy
            log.info("need on message=%s skipped: answered in the group", r["id"])
            continue
        handle_need({**n, "conv_id": conv_id, "inbox_id": r["inbox_id"], "contact_id": r["contact_id"],
                     "author": r["author"], "group_name": r["group_name"], "message_at": r["created_at"]})
    with _db_lock:
        db().execute(f"UPDATE messages SET state='done' WHERE id IN ({','.join('?' * len(ids))})", ids)


def release_held():
    now = datetime.now(timezone.utc)
    for n in q("SELECT id, contact_id, found_at FROM needs WHERE status='held'"):
        if time.time() - n["found_at"] > HOLD_MAX_HOURS * 3600:
            x("UPDATE needs SET status='skipped:expired' WHERE id=?", (n["id"],))
            continue
        inputs = policy_inputs(n["contact_id"], now)
        if quiet_for(now, inputs["tester"]):
            continue
        if inputs["opted_out"] or inputs["sent_today"] >= DAILY_SEND_CAP or (
                inputs["last_offer_at"] and time.time() - inputs["last_offer_at"] < cooldown_secs(inputs["tester"])):
            x("UPDATE needs SET status='skipped:policy_on_release' WHERE id=?", (n["id"],))
            continue
        x("UPDATE needs SET status='pending' WHERE id=?", (n["id"],))
        send_offer(n["id"])


def prune(now=None):
    """Group messages are kept for the classifier's context, the FAQ and the report, not for ever: the processed
    ones older than MESSAGES_KEEP_DAYS go (the conversation itself stays in Chatwoot)."""
    cutoff = (now or time.time()) - MESSAGES_KEEP_DAYS * 86400
    for table in ("reply_checks", "guard_fixes"):  # level 4 counters for the report: same horizon
        db().execute(f"DELETE FROM {table} WHERE at < ?", (cutoff,))
    return db().execute("DELETE FROM messages WHERE state != 'new' AND created_at < ?", (cutoff,)).rowcount


def loop():
    last_prune = last_portrait = last_callbacks = 0
    while True:
        time.sleep(BATCH_SECONDS)
        try:
            if time.time() - last_callbacks > 60:
                last_callbacks = time.time()
                try:
                    callbacks_tick()
                except Exception as e:  # voice down: the next minute
                    log.warning("callbacks: %s", str(e)[:160])
            if time.time() - last_portrait > portraitmod.EVERY:
                last_portrait = time.time()
                portrait_tick()
            if time.time() - last_prune > 3600:
                last_prune = time.time()
                n = prune()
                if n:
                    log.info("pruned %s group messages older than %s days", n, MESSAGES_KEEP_DAYS)
            for r in q("SELECT DISTINCT conv_id FROM messages WHERE state='new'"):
                try:
                    process_group(r["conv_id"])
                except Exception as e:  # keep the batch for the next tick (LLM down, 429 from the gateway)
                    log.warning("group=%s: %s", r["conv_id"], str(e)[:200])
            release_held()
        except Exception:
            log.exception("loop")


# ---------------------------------------------------------------- metrics and offline evaluation

def stats():
    by_status = {r["status"]: r["n"] for r in q("SELECT status, COUNT(*) AS n FROM needs GROUP BY status")}
    by_service = {r["service"]: r["n"] for r in q("SELECT service, COUNT(*) AS n FROM needs GROUP BY service")}
    lat = [r["d"] for r in q("SELECT sent_at - message_at AS d FROM needs WHERE status='sent'")]
    return {"messages_stored": q("SELECT COUNT(*) AS n FROM messages")[0]["n"], "needs_by_status": by_status,
            "needs_by_service": by_service, "optouts": q("SELECT COUNT(*) AS n FROM optout")[0]["n"],
            "median_seconds_message_to_offer": round(statistics.median(lat)) if lat else None,
            "send_mode": SEND_MODE}


def dialog_evaluate(path):
    """Level 1 against labelled snippets (dialog/samples.json) with the real model: per field, what was found right,
    what was missed, what was accepted although it should not have been."""
    with open(path, encoding="utf-8") as f:
        samples = json.load(f)["samples"]
    score = {f: {"ok": 0, "missed": 0, "wrong": 0} for f in dialogx.FIELDS}
    took = []
    for s in samples:
        turns = [{"id": i, "who": "assistant" if who == "a" else "person", "text": t}
                 for i, (who, t) in enumerate(s["dialog"], 1)]
        since = s.get("since", 0)
        raw = []
        def call(system, user, schema):
            t0 = time.time()
            raw.append(llm_json(system, user, schema))
            took.append(time.time() - t0)
            return raw[-1]
        profile, changed = (dialogx.extract(turns, since, s.get("known") or {}, call)
                            if dialogx.worth_asking(turns, since) else ({}, []))
        bad = []
        for f in dialogx.FIELDS:
            want, got = s["expect"].get(f), (profile.get(f) or {}).get("value") if f in changed else None
            if want is None and got is None:
                continue
            if want is not None and got is not None and (
                    dialogx.norm(want) in dialogx.norm(str(got)) if f == "house" else got == want):
                score[f]["ok"] += 1
                continue
            score[f]["missed" if got is None else "wrong"] += 1
            bad.append(f"{f}: want {want!r} got {got!r}")
        if bad:
            print(f"#{s['id']} " + "; ".join(bad) + (f"\n    model: {raw[-1][:300]}" if raw else "\n    (gate: no call)"))
    for f, c in score.items():
        print(f"{f:11} ok={c['ok']} missed={c['missed']} wrong={c['wrong']}")
    took.sort()
    print(f"samples={len(samples)} model={LLM_MODEL} calls={len(took)}"
          + (f" seconds median={statistics.median(took):.1f} max={took[-1]:.1f}" if took else ""))


def evaluate(path):
    """Samples: [{"id": 1, "author": "A", "text": "...", "expect": "service id" | null}, ...]. One batch per 20."""
    samples = json.load(open(path, encoding="utf-8"))
    rows = [{"id": s["id"], "contact_id": hash(s.get("author", s["id"])), "text": s["text"]} for s in samples]
    got = {}
    for i in range(0, len(rows), BATCH_MAX):
        chunk = rows[i:i + BATCH_MAX]
        if any(prefilter(r["text"]) for r in chunk):
            got.update({n["message_id"]: n for n in classify([], chunk) if n["confidence"] >= MIN_CONFIDENCE})
    tp = fp = fn = 0
    for s in samples:
        g = got.get(s["id"])
        ok = (g and g["service"]) == s.get("expect")
        tp += bool(ok and s.get("expect"))
        fp += bool(g and not ok)
        fn += bool(s.get("expect") and not ok)
        mark = "ok  " if ok or (not g and not s.get("expect")) else "MISS"
        print(f"{mark} #{s['id']:<3} expect={s.get('expect')} got={g and g['service']} "
              f"conf={g and round(g['confidence'], 2)} | {s['text'][:70]}")
    p = tp / (tp + fp) if tp + fp else 0.0
    r = tp / (tp + fn) if tp + fn else 0.0
    print(f"\nprecision {p:.2f}  recall {r:.2f}  (tp {tp}, fp {fp}, fn {fn}, n {len(samples)}, model {LLM_MODEL})")


SERVICE_NAMES = {k: s["name"] for k, s in CATALOG.items()}


def offer_outcome(n, optout_at):
    """What happened to one sent offer, read back from its Chatwoot conversation."""
    st, msgs = cw("GET", f"/conversations/{n['offer_conv_id']}/messages")
    _, conv = cw("GET", f"/conversations/{n['offer_conv_id']}")
    msgs = (msgs or {}).get("payload") or [] if st == 200 else []
    public = [m for m in msgs if not m.get("private")]
    offer = next((m for m in public if m.get("message_type") == 1), {})
    replies = [m for m in public if m.get("message_type") == 0 and m.get("created_at", 0) <= n["sent_at"] + 86400]
    labels = (conv or {}).get("labels") or []
    return {"delivery": offer.get("status") or "unknown", "replied": bool(replies),
            "optout": bool(optout_at and optout_at >= n["sent_at"]), "lead": "lead" in labels,
            "handoff": (conv or {}).get("status") == "open"}


def rating_report():
    """The buyer rating against what happened. People are grouped by the prior score (portrait.py prior: from the
    groups alone, before any dialog with us), since the full score already counts a reply and stated facts. For each
    group: how many got an offer, replied, became qualified, reached a manager (the seller's handoff or the label
    lead), said «стоп». Returns the rows; prints a table and a verdict."""
    people = q("SELECT contact_id, prior, tier FROM portraits")
    handed = {r["contact_id"] for r in q("SELECT contact_id FROM handoffs")}
    optouts = {r["contact_id"]: r["at"] for r in q("SELECT contact_id, at FROM optout")}
    rows = {t: {"people": 0, "offered": 0, "replied": 0, "qualified": 0, "manager": 0, "optout": 0}
            for t in ("HOT", "WARM", "COLD")}
    for p in people:
        t = portraitmod.tier_of(p["prior"]) or p["tier"]
        r = rows[t]
        r["people"] += 1
        sent = q("SELECT * FROM needs WHERE contact_id=? AND status='sent' AND offer_conv_id IS NOT NULL",
                 (p["contact_id"],))
        outs = [offer_outcome(n, optouts.get(p["contact_id"])) for n in sent]
        r["offered"] += bool(sent)
        r["replied"] += any(o["replied"] for o in outs)
        r["manager"] += p["contact_id"] in handed or any(o["lead"] for o in outs)
        prof = load_profile(p["contact_id"])
        r["qualified"] += bool(prof) and dialog_stages.stage(prof) == "QUALIFIED"
    for o in q("SELECT prior FROM optout_tiers"):
        if o["prior"] in rows:
            rows[o["prior"]]["people"] += 1
            rows[o["prior"]]["optout"] += 1
    pct = lambda a, b: f"{a}/{b}" + (f" ({round(100 * a / b)}%)" if b else "")  # noqa: E731
    print("Рейтинг до диалога (только по группам) против исходов")
    print(f"{'группа':<10}{'людей':>6}  {'предложение':<12}{'ответил':<14}{'квалифицирован':<16}{'менеджеру':<14}стоп")
    for t, r in rows.items():
        n = r["people"]
        print(f"{portraitmod.TIERS[t]:<10}{n:>6}  {pct(r['offered'], n):<12}{pct(r['replied'], n):<14}"
              f"{pct(r['qualified'], n):<16}{pct(r['manager'], n):<14}{pct(r['optout'], n)}")
    total = sum(r["people"] for r in rows.values())
    rate = lambda t: (rows[t]["replied"] + rows[t]["manager"]) / rows[t]["people"] if rows[t]["people"] else None  # noqa
    if total < 20:
        verdict = f"мало данных для вывода: {total} человек из 20"
    elif all(rate(t) is not None for t in rows) and rate("HOT") >= rate("WARM") >= rate("COLD"):
        verdict = "рейтинг работает: горячие отвечают и доходят до менеджера чаще тёплых, тёплые чаще холодных"
    else:
        verdict = "рейтинг не разделяет исходы: веса в portrait.py rating() стоит поправить по этой таблице"
    print("Вывод:", verdict)
    return rows, verdict


def backfill_events():
    """Replay the history into the orchestrator (cards in Twenty): every need, offer, first reply, handoff and
    opt-out we have, in time order. Safe to rerun: each event has its `once` key, the same the live hooks use."""
    global EVENTS
    sys.path.insert(1, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "events"))
    from outbox import Outbox
    EVENTS = Outbox(os.path.join(os.path.dirname(DB_PATH), "outbox.db"), "group-watcher")  # serve's thread sends
    if not EVENTS.enabled:
        sys.exit("ORCH_TOKEN is empty")
    queued = []
    for n in map(dict, q("SELECT * FROM needs WHERE confidence >= ? ORDER BY message_at", (MIN_CONFIDENCE,))):
        svc = {"service": n["service"], "service_name": service_name(n["service"]), **channel_of(n["inbox_id"])}
        queued.append((n["message_at"], "need.detected", n["contact_id"], dict(svc, quote=n["quote"],
                       group=n["group_name"], need_id=n["id"], confidence=n["confidence"], decision=n["status"],
                       cw_conversation_id=n["conv_id"]), n, f"need:{n['id']}"))
        if n["status"] != "sent" or not n["offer_conv_id"]:
            continue
        queued.append((n["sent_at"], "offer.sent", n["contact_id"], dict(svc, need_id=n["id"], path=n["path"],
                       cw_conversation_id=n["offer_conv_id"]), n, f"offer:{n['id']}"))
        st, msgs = cw("GET", f"/conversations/{n['offer_conv_id']}/messages")
        msgs = sorted((msgs or {}).get("payload") or [] if st == 200 else [], key=lambda m: m.get("created_at", 0))
        reply = next((m for m in msgs if not m.get("private") and m.get("message_type") == 0), None)
        if reply:
            queued.append((reply["created_at"], "dm.replied", n["contact_id"], dict(svc, text=(reply.get("content") or "")[:500],
                           cw_conversation_id=n["offer_conv_id"]), n, f"reply:{n['offer_conv_id']}"))
        hand = next((m for m in msgs if m.get("private") and (m.get("sender") or {}).get("type") == "agent_bot"
                     and (m.get("sender") or {}).get("name") == SELLER_BOT), None)
        if hand:
            queued.append((hand["created_at"], "lead.handoff", n["contact_id"], dict(svc, note=(hand.get("content") or "")[:800],
                           cw_conversation_id=n["offer_conv_id"]), n, f"handoff:{hand['id']}"))
    for o in q("SELECT contact_id, at FROM optout"):
        queued.append((o["at"], "optout", o["contact_id"], {"where": "history"}, {}, f"optout:{o['contact_id']}"))
    sent = 0
    for at, type, contact, data, n, once in sorted(queued, key=lambda t: t[0] or 0):
        if EVENTS.emit(type, contact, data, name=n.get("author") if n else None,
                       house=n.get("group_name") if n else None, once=once, at=at):
            sent += 1
    print(f"queued {sent} of {len(queued)} events (the rest were sent before); the service delivers them")


def report(days=1.0):
    since = time.time() - days * 86400
    msgs = q("SELECT COUNT(*) AS n FROM messages WHERE created_at >= ?", (since,))[0]["n"]
    needs = q("SELECT * FROM needs WHERE found_at >= ? ORDER BY id", (since,))
    optouts = {r["contact_id"]: r["at"] for r in q("SELECT * FROM optout")}
    sent = [n for n in needs if n["status"] == "sent" and n["offer_conv_id"]]
    outs = [offer_outcome(n, optouts.get(n["contact_id"])) for n in sent]
    lat = sorted(n["sent_at"] - n["message_at"] for n in sent)
    count = lambda k: sum(o[k] for o in outs)  # noqa: E731
    by_status, by_service = {}, {}
    for n in needs:
        by_status[n["status"]] = by_status.get(n["status"], 0) + 1
        by_service[n["service"]] = by_service.get(n["service"], 0) + 1
    delivery = {}
    for o in outs:
        delivery[o["delivery"]] = delivery.get(o["delivery"], 0) + 1
    pct = lambda a: f"{a} ({round(100 * a / len(outs))}%)" if outs else str(a)  # noqa: E731
    lines = [
        f"group-watcher за {days:g} сут. (режим {SEND_MODE}, модель {LLM_MODEL})",
        f"Сообщений в группах: {msgs}. Найдено потребностей: {len(needs)}. Отправлено предложений: {len(sent)}.",
        "По услугам: " + (", ".join(f"{SERVICE_NAMES.get(k, k)} {v}" for k, v in
                                     sorted(by_service.items(), key=lambda kv: -kv[1])) or "нет"),
        "Решения: " + (", ".join(f"{k} {v}" for k, v in sorted(by_status.items())) or "нет"),
        f"От сообщения в группе до предложения: медиана {round(statistics.median(lat))} с, "
        f"максимум {round(lat[-1])} с." if lat else "От сообщения до предложения: нет отправок.",
        "Доставка: " + (", ".join(f"{k} {v}" for k, v in sorted(delivery.items())) or "нет"),
        f"Ответили за 24 ч: {pct(count('replied'))}. Отказ «стоп»: {pct(count('optout'))}. "
        f"Лид (метка lead): {pct(count('lead'))}. Передано менеджеру: {pct(count('handoff'))}.",
    ]
    ga = q("SELECT source, latency FROM group_answers WHERE at >= ?", (since,))
    posted = [r for r in ga if r["source"] in ("cache", "model")]
    if ga:
        gl = sorted(r["latency"] for r in posted if r["latency"] is not None)
        lines.append(f"Вопросы в группе: {len(ga)}, ответили в группе {len(posted)} "
                     f"(из кеша {sum(r['source'] == 'cache' for r in posted)}), "
                     f"медиана до ответа {round(statistics.median(gl))} с." if gl else
                     f"Вопросы в группе: {len(ga)}, ответов в группе нет.")
    paths = sorted({n["path"] or "A" for n in sent})
    if len(paths) > 1:  # A/B comparison: same funnel per send path
        for path in paths:
            po = [o for n, o in zip(sent, outs) if (n["path"] or "A") == path]
            pl = sorted(n["sent_at"] - n["message_at"] for n in sent if (n["path"] or "A") == path)
            share = lambda k: f"{sum(o[k] for o in po)}/{len(po)}"  # noqa: E731
            lines.append(f"Путь {path}: отправлено {len(po)}, медиана до предложения {round(statistics.median(pl))} с, "
                         f"ответили {share('replied')}, стоп {share('optout')}, лид {share('lead')}, "
                         f"менеджеру {share('handoff')}.")
    tiers = {r["tier"]: r["n"] for r in q("SELECT tier, COUNT(*) AS n FROM portraits GROUP BY tier")}
    hs = {r["trigger"]: r["n"] for r in q("SELECT trigger, COUNT(*) AS n FROM hints_sent WHERE at >= ? GROUP BY trigger",
                                         (since,))}
    if tiers or hs:
        lines.append("Портреты: " + (", ".join(f"{portraitmod.TIERS[t]} {tiers[t]}" for t in ("HOT", "WARM", "COLD")
                                              if t in tiers) or "нет")
                     + ". Подсказки оператору: " + (", ".join(f"{hintsmod.TRIGGERS[k].lower()} {v}"
                                                             for k, v in hs.items()) or "нет") + ".")
    gf = q("SELECT codes FROM guard_fixes WHERE at >= ?", (since,))
    if gf:
        fixed = {}
        for r in gf:
            for c in filter(None, r["codes"].split(",")):
                fixed[c] = fixed.get(c, 0) + 1
        lines.append(f"Исправлено до отправки: {len(gf)} ответов ("
                     + ", ".join(f"{dialog_check.LABELS.get(k, k)} {v}" for k, v in sorted(fixed.items())) + ").")
    rc = q("SELECT codes FROM reply_checks WHERE at >= ?", (since,))
    if rc:
        flagged = {}
        for r in rc:
            for c in filter(None, r["codes"].split(",")):
                flagged[c] = flagged.get(c, 0) + 1
        lines.append(f"Проверка ответов продавца: {len(rc)} ответов, с нарушениями {sum(bool(r['codes']) for r in rc)}"
                     + (" (" + ", ".join(f"{dialog_check.LABELS.get(k, k)} {v}" for k, v in sorted(flagged.items()))
                        + ")" if flagged else "") + ".")
    print("\n".join(lines))
    return {"messages": msgs, "needs": len(needs), "sent": len(sent), "by_status": by_status,
            "by_service": by_service, "delivery": delivery, "outcomes": outs}


def reply_audit(pages=3):
    """Level 4 over the seller's past replies in Chatwoot (private chats, newest conversations first): prints each
    reply that breaks a rule. The stage is not known for the past, so the handoff rule is not judged here."""
    total, flagged = 0, 0
    for page in range(1, pages + 1):
        st, b = cw("GET", f"/conversations?status=all&page={page}")
        convs = (((b or {}).get("data") or {}).get("payload") or []) if isinstance(b, dict) else []
        for c in convs:
            if c.get("group_type") == "group":
                continue
            st, m = cw("GET", f"/conversations/{c['id']}/messages")
            rows = (m or {}).get("payload") or [] if isinstance(m, dict) else []
            said = ""
            for r in rows:
                if r.get("private"):
                    continue
                if r.get("message_type") == 0:
                    said += "\n" + (r.get("content") or "")
                    continue
                s_ = r.get("sender") or {}
                if r.get("message_type") != 1 or s_.get("type") != "agent_bot" or s_.get("name") != SELLER_BOT:
                    continue
                total += 1
                issues = dialog_check.check(r.get("content") or "", catalog_sums(), None, person_text=said[-3000:])
                if issues:
                    flagged += 1
                    when = datetime.fromtimestamp(r["created_at"], LOCAL).strftime("%d.%m %H:%M")
                    print(f"conv {c['id']} msg {r['id']} {when}: {dialog_check.note(issues)}\n"
                          f"   {(r.get('content') or '')[:200]!r}")
        if not convs:
            break
    print(f"{flagged} of {total} seller replies break a rule")


def forget(contact_id):
    x("DELETE FROM optout WHERE contact_id=?", (contact_id,))
    x("DELETE FROM needs WHERE contact_id=?", (contact_id,))
    x("DELETE FROM messages WHERE contact_id=?", (contact_id,))
    FAQ.forget_contact(contact_id)
    pst = forget_profile(contact_id)
    st, _ = cw("PATCH", f"/contacts/{contact_id}", {"custom_attributes": {OPTOUT_ATTR: False}})
    print(f"contact {contact_id}: opt-out, offers, cooldown and profile cleared; Chatwoot attributes HTTP {st}, {pst}")


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    cmd = sys.argv[1] if len(sys.argv) > 1 else "serve"
    if cmd == "stats":
        print(json.dumps(stats(), ensure_ascii=False, indent=2))
    elif cmd == "eval" and len(sys.argv) == 3:
        evaluate(sys.argv[2])
    elif cmd == "report" and len(sys.argv) <= 3:
        report(float(sys.argv[2]) if len(sys.argv) == 3 else 1.0)
    elif cmd == "reply-audit" and len(sys.argv) <= 3:
        reply_audit(int(sys.argv[2]) if len(sys.argv) == 3 else 3)
    elif cmd == "forget" and len(sys.argv) == 3 and sys.argv[2].isdigit():
        forget(int(sys.argv[2]))
    elif cmd == "dialog-eval" and len(sys.argv) == 3:
        dialog_evaluate(sys.argv[2])
    elif cmd == "profile" and len(sys.argv) == 3 and sys.argv[2].isdigit():
        print(json.dumps(load_profile(int(sys.argv[2])), ensure_ascii=False, indent=2))
    elif cmd == "portrait" and len(sys.argv) >= 3 and sys.argv[2].isdigit():
        r = build_portrait(int(sys.argv[2]), write="--save" in sys.argv)
        print(json.dumps(r and {"portrait": r[0], "score": r[1], "tier": r[2], "why": r[3]}, ensure_ascii=False,
                         indent=2))
    elif cmd == "rating-report":
        rating_report()
    elif cmd == "portraits":
        for r in q("SELECT contact_id, score, tier, data, datetime(updated_at,'unixepoch') AS at FROM portraits "
                   "ORDER BY score DESC"):
            print(f"{r['score']:>3} {portraitmod.TIERS[r['tier']]:<9} contact {r['contact_id']:<5} {r['at']}  "
                  f"{json.loads(r['data']).get('summary', '')[:150]}")
    elif cmd == "events-backfill":
        db()
        backfill_events()
    elif cmd == "faq":
        for r in q("SELECT id, hits, kb_version, disabled, datetime(created_at,'unixepoch') AS at, question, answer, "
                   "conv_id, author FROM faq ORDER BY hits DESC, id DESC"):
            where = f"chat group={r['conv_id']} by {r['author']}" if r["conv_id"] else f"kb={r['kb_version']}"
            print(f"#{r['id']} hits={r['hits']} {where}{' OFF' if r['disabled'] else ''} {r['at']}\n"
                  f"  ? {r['question'][:150]}\n  > {r['answer'][:300]}")
    elif cmd == "faq-ask" and len(sys.argv) == 3:
        t = time.time()
        answer, faq_id, source = FAQ.lookup_or_generate(sys.argv[2])
        print(f"{source} faq={faq_id} {time.time() - t:.1f}s candidate={faqmod.is_candidate(sys.argv[2], FAQ.roots)}"
              f"\n{answer}")
    elif cmd == "faq-off" and len(sys.argv) == 3 and sys.argv[2].isdigit():
        x("UPDATE faq SET disabled=1 WHERE id=?", (int(sys.argv[2]),))
        print("disabled", sys.argv[2])
    elif cmd == "serve":
        if not (CW_TOKEN and WEBHOOK_SECRET and LLM_KEY):
            log.warning("CW_API_TOKEN / WEBHOOK_SECRET / LLM_KEY missing: run bootstrap.py group-watcher; "
                        "webhooks are refused until then")
        if SEND_MODE not in ("auto", "approve", "dry"):
            sys.exit(f"SEND_MODE must be auto, approve or dry, not {SEND_MODE!r}")
        db()
        global EVENTS
        sys.path.insert(1, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "events"))
        from outbox import Outbox
        EVENTS = Outbox(os.path.join(os.path.dirname(DB_PATH), "outbox.db"), "group-watcher").start()
        log.info("events: %s", "on" if EVENTS.enabled else "off (no ORCH_TOKEN)")
        threading.Thread(target=loop, daemon=True).start()
        threading.Thread(target=dialog_loop, daemon=True).start()
        log.info("serving :8080 mode=%s label=%s model=%s dialog=%s", SEND_MODE, WATCH_LABEL, LLM_MODEL, DIALOG_EXTRACT)
        ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
