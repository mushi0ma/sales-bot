#!/usr/bin/env python3
"""Telegram userbot <-> Chatwoot bridge (docs/SETUP.md, «Telegram»). TEST DATA ONLY.

A real Telegram account (MTProto, Kurigram: the maintained Pyrogram fork; Telethon was archived in February 2026),
not a bot: residents see a person with a username.

  private chats  -> Chatwoot API inbox (public client API: contact "tg:<user_id>", conversation, incoming message,
                    photos/voice/documents as attachments). Chatwoot's outgoing messages (bot or operator) come back
                    on the inbox webhook (HMAC-signed) and are sent from the account: read receipt, "typing…" for a
                    while that grows with the length, then the text and attachments.
                    What the owner types from their phone in an allowed private chat is mirrored into the conversation
                    as an operator message (CW_OPERATOR_TOKEN), so Chatwoot and the agent see the whole dialog.
  groups         -> Chatwoot, as the fork keeps WhatsApp groups: one group conversation in the API inbox, each message
                    incoming from its author's own contact (the salesbot patch chatwoot-api-group-messages adds the
                    endpoint), so group-watcher reads Telegram groups the way it reads WhatsApp ones. The group
                    conversation carries WATCH_LABEL from its first message. Chatwoot's outgoing messages there (group-watcher's answers)
                    go to the group, as a reply when they reply to a message. Also kept in /data/userbot.db
                    `group_messages`: who wrote in an allowed group may be written to first and is served in private.
  first contact  -> Chatwoot can write first to a member of an allowed group who never wrote to the account
                    (bootstrap.py tg-outreach): the bridge sends it and from then on handles that private chat.

DEFAULT DENY. The account may be a person's account with personal chats: nothing is read, stored or forwarded
unless the chat was allowed by the account owner. To allow a chat, write `/salesbot allow` in it FROM THIS
ACCOUNT (in a group, or in a private chat with a tester); `/salesbot deny` revokes, `/salesbot status` reports to
Saved Messages. The command message is deleted right away. A private chat with someone who wrote in an allowed
group counts as allowed (as on WhatsApp, where a member of the watched group reaches the seller in private), unless
the chat has messages from before their first message in the group: that is the owner's own acquaintance, and it
stays private until the owner allows it. `/salesbot deny` in a private chat wins over the group rule. Saved Messages
is never bridged. In a group only what is written after it was allowed reaches Chatwoot. Logs carry ids and lengths,
never message text.

    python3 -I userbot.py login     # once, interactive: phone, code, 2FA password -> /data/kurigram.session
    python3 -I userbot.py migrate   # once, instead of login: carry the Telethon login (/data/userbot.session) over
    python3 -I userbot.py run       # the service (default)

Env: TG_API_ID, TG_API_HASH (my.telegram.org), CW_URL, CW_ACCOUNT_ID, CW_INBOX_IDENTIFIER (API inbox),
     CW_WEBHOOK_SECRET, CW_OPERATOR_TOKEN (an agent of this inbox only: groups, and the owner's phone messages),
     CW_INBOX_ID (the inbox's numeric id, for groups), WATCH_LABEL (default salesbot-watch),
     SEND_MIN_INTERVAL (s between sends to one chat, default 3), SEND_MAX_PER_HOUR (all chats, default 30),
     MEDIA_MAX_MB (default 20).
"""
import asyncio, hashlib, hmac, io, json, logging, os, sqlite3, sys, time
from datetime import datetime, timezone
from urllib.parse import urlsplit

DATA = os.environ.get("DATA_DIR", "/data")
SESSION_NAME = "kurigram"  # Kurigram keeps the login in /data/kurigram.session
SESSION = os.path.join(DATA, SESSION_NAME + ".session")
TELETHON_SESSION = os.path.join(DATA, "userbot.session")  # the old login, kept for a rollback until removed by hand
MIGRATING = -1  # user_id in kurigram.session while migrate runs: Kurigram starts without a prompt, run() refuses it
DB = os.path.join(DATA, "userbot.db")
API_ID = int(os.environ.get("TG_API_ID") or 0)
API_HASH = os.environ.get("TG_API_HASH", "")
CW_URL = os.environ.get("CW_URL", "http://cw-rails:3000").rstrip("/")
CW_ACCOUNT = os.environ.get("CW_ACCOUNT_ID", "")
INBOX = os.environ.get("CW_INBOX_IDENTIFIER", "")
WEBHOOK_SECRET = os.environ.get("CW_WEBHOOK_SECRET", "")
OPERATOR_TOKEN = os.environ.get("CW_OPERATOR_TOKEN", "")
INBOX_ID = os.environ.get("CW_INBOX_ID", "")
WATCH_LABEL = os.environ.get("WATCH_LABEL", "salesbot-watch")
SEND_MIN_INTERVAL = float(os.environ.get("SEND_MIN_INTERVAL", "3"))
SEND_MAX_PER_HOUR = int(os.environ.get("SEND_MAX_PER_HOUR", "30"))
MEDIA_MAX = int(float(os.environ.get("MEDIA_MAX_MB", "20")) * 1024 * 1024)
WEBHOOK_MAX_SKEW = 300
BACKFILL_EVERY = int(os.environ.get("BACKFILL_EVERY", "300"))
MIRROR_PREFIX = "tgm:"  # source_id of messages mirrored from the owner's phone: not sent back to Telegram
CMD = "/salesbot"

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%Y-%m-%dT%H:%M:%S")
log = logging.getLogger("tg-userbot")
logging.getLogger("pyrogram").setLevel(logging.WARNING)
logging.getLogger("aiohttp.access").setLevel(logging.WARNING)


def db():
    c = sqlite3.connect(DB, timeout=10)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    return c


def init_db():
    os.umask(0o077)
    with db() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS allowed_chats (chat_id INTEGER PRIMARY KEY, kind TEXT NOT NULL, title TEXT,
            allowed_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS contacts (tg_user_id INTEGER PRIMARY KEY, source_id TEXT NOT NULL,
            conversation_id INTEGER);
        CREATE TABLE IF NOT EXISTS group_messages (chat_id INTEGER NOT NULL, msg_id INTEGER NOT NULL,
            chat_title TEXT, sender_id INTEGER, sender_name TEXT, sender_username TEXT, sent_at TEXT NOT NULL,
            text TEXT, reply_to INTEGER, has_media INTEGER NOT NULL DEFAULT 0, consumed_at TEXT,
            PRIMARY KEY (chat_id, msg_id));
        CREATE TABLE IF NOT EXISTS deliveries (delivery_id TEXT PRIMARY KEY, seen_at TEXT NOT NULL);
        -- Telegram message <-> Chatwoot message in a group conversation: replies both ways.
        CREATE TABLE IF NOT EXISTS msg_map (chat_id INTEGER NOT NULL, tg_msg_id INTEGER NOT NULL,
            cw_msg_id INTEGER NOT NULL, PRIMARY KEY (chat_id, tg_msg_id));
        CREATE INDEX IF NOT EXISTS msg_map_cw ON msg_map (cw_msg_id);
        -- Since when an allowed group's messages go to Chatwoot.
        CREATE TABLE IF NOT EXISTS group_bridge (chat_id INTEGER PRIMARY KEY, since TEXT NOT NULL);
        -- A private chat with a member of an allowed group: 'lead' (new, reached us through the group), 'personal'
        -- (the chat has older history: the owner's acquaintance), 'denied' (the owner's /salesbot deny).
        CREATE TABLE IF NOT EXISTS private_rules (user_id INTEGER PRIMARY KEY, rule TEXT NOT NULL, at TEXT NOT NULL);
        """)


class SentIds:
    """Ids of messages this process sent, kept until their own event comes back (then dropped) and at most CAP of
    them: a set that only grew was a slow leak of the long-running process."""
    CAP = 5000

    def __init__(self):
        self.ids = {}

    def add(self, msg_id):
        self.ids[msg_id] = None
        while len(self.ids) > self.CAP:
            del self.ids[next(iter(self.ids))]

    def take(self, msg_id):
        """True (and forgotten) when this process sent the message."""
        if msg_id not in self.ids:
            return False
        del self.ids[msg_id]
        return True

    def __contains__(self, msg_id):
        return msg_id in self.ids


DELIVERIES_KEEP_DAYS = 7  # Chatwoot retries a webhook for minutes, not days


def prune():
    with db() as c:
        c.execute("DELETE FROM deliveries WHERE seen_at < ?",
                  (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - DELIVERIES_KEEP_DAYS * 86400)),))


def allowed(chat_id):
    with db() as c:
        return c.execute("SELECT 1 FROM allowed_chats WHERE chat_id=?", (chat_id,)).fetchone() is not None


ME_ID = None  # the account's own user id (Saved Messages), set in run()


def allow(chat_id, kind, title):
    with db() as c:
        c.execute("INSERT OR REPLACE INTO allowed_chats VALUES (?,?,?,?)", (chat_id, kind, title, now_iso()))
        if kind == "private":
            c.execute("DELETE FROM private_rules WHERE user_id=?", (chat_id,))
        if kind == "group":
            c.execute("INSERT OR REPLACE INTO group_bridge (chat_id, since) VALUES (?,?)", (chat_id, now_iso()))


def bridge_since(chat_id):
    """Messages of an allowed group from this moment go to Chatwoot; a group allowed before the bridge existed
    starts now, so its history never reaches group-watcher as new messages."""
    with db() as c:
        c.execute("INSERT OR IGNORE INTO group_bridge (chat_id, since) VALUES (?,?)", (chat_id, now_iso()))
        return c.execute("SELECT since FROM group_bridge WHERE chat_id=?", (chat_id,)).fetchone()[0]


def map_msg(chat_id, tg_msg_id, cw_msg_id):
    with db() as c:
        c.execute("INSERT OR REPLACE INTO msg_map VALUES (?,?,?)", (chat_id, tg_msg_id, cw_msg_id))


def cw_msg_of(chat_id, tg_msg_id):
    with db() as c:
        r = c.execute("SELECT cw_msg_id FROM msg_map WHERE chat_id=? AND tg_msg_id=?", (chat_id, tg_msg_id)).fetchone()
    return r[0] if r else None


def tg_msg_of(chat_id, cw_msg_id):
    with db() as c:
        r = c.execute("SELECT tg_msg_id FROM msg_map WHERE chat_id=? AND cw_msg_id=?", (chat_id, cw_msg_id)).fetchone()
    return r[0] if r else None


def deny(chat_id, private):
    with db() as c:
        c.execute("DELETE FROM allowed_chats WHERE chat_id=?", (chat_id,))
        if private:
            c.execute("INSERT OR REPLACE INTO private_rules VALUES (?,?,?)", (chat_id, "denied", now_iso()))


def private_rule(user_id):
    with db() as c:
        r = c.execute("SELECT rule FROM private_rules WHERE user_id=?", (user_id,)).fetchone()
    return r[0] if r else None


def set_private_rule(user_id, rule):
    with db() as c:
        c.execute("INSERT OR IGNORE INTO private_rules VALUES (?,?,?)", (user_id, rule, now_iso()))


def first_group_message_at(user_id):
    with db() as c:
        r = c.execute("SELECT MIN(g.sent_at) FROM group_messages g JOIN allowed_chats a ON a.chat_id = g.chat_id "
                      "WHERE g.sender_id=?", (user_id,)).fetchone()
    return r[0] if r else None


def private_allowed(user_id):
    """Allowed by the owner, or a member of an allowed group whose private chat began through the group
    (classified 'lead' by run()'s classify()). Never Saved Messages, never after the owner's deny."""
    if user_id == ME_ID:
        return False
    rule = private_rule(user_id)
    if rule == "denied":
        return False
    return allowed(user_id) or (rule == "lead" and seen_in_allowed_group(user_id))


def contact_source(p):
    """The contact inbox source_id of a webhook payload's conversation. Chatwoot serializes
    conversation.contact_inbox as a GlobalID string there; the embedded message carries it as a dict."""
    conv = p.get("conversation") or {}
    for ci in [conv.get("contact_inbox")] + [((m or {}).get("conversation") or {}).get("contact_inbox")
                                             for m in conv.get("messages") or []]:
        if isinstance(ci, dict) and ci.get("source_id"):
            return ci["source_id"]
    return None


def tg_identifier(ident):
    """'tg:123' -> 123 (a user), 'tg:-100123' -> -100123 (a group); None for anything else."""
    v = ident[3:] if ident.startswith("tg:") else ""
    return int(v) if v.lstrip("-").isdigit() else None


def seen_in_allowed_group(user_id):
    """A member who wrote in an allowed group: Chatwoot may contact them first (outreach)."""
    with db() as c:
        return user_id != ME_ID and c.execute(
            "SELECT 1 FROM group_messages g JOIN allowed_chats a ON a.chat_id = g.chat_id "
            "WHERE g.sender_id=? LIMIT 1", (user_id,)).fetchone() is not None


def now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def display_name(u):
    if u is None:
        return ""
    name = " ".join(x for x in (getattr(u, "first_name", None), getattr(u, "last_name", None)) if x)
    return name or getattr(u, "title", "") or ""


def iso(dt):
    """A message date as stored: UTC. Kurigram gives naive local datetimes (datetime.fromtimestamp)."""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(dt.timestamp()))


def raw_text(msg):
    """The message's plain text: the text, or the caption of a photo or file."""
    return str(msg.text or msg.caption or "")


MEDIA_KINDS = (("voice", ".ogg", "audio/ogg"), ("video_note", ".mp4", "video/mp4"), ("photo", ".jpg", "image/jpeg"),
               ("audio", "", "audio/mpeg"), ("video", ".mp4", "video/mp4"), ("animation", ".mp4", "video/mp4"),
               ("document", "", "application/octet-stream"))


def media_of_message(msg):
    """(kind, file object, file name, mime) of what Chatwoot can take as an attachment, or None (text, a link
    preview, a sticker, a poll, a location)."""
    for kind, ext, mime in MEDIA_KINDS:
        f = getattr(msg, kind, None)
        if f is not None:
            mime = getattr(f, "mime_type", None) or mime
            return kind, f, getattr(f, "file_name", None) or f"{kind}{ext}", mime
    return None


def send_method(file_type, name):
    """Which Kurigram send_* carries a Chatwoot attachment: an .ogg/.oga audio is a voice note, as before."""
    if file_type == "audio" and name.endswith((".ogg", ".oga")):
        return "send_voice"
    return {"image": "send_photo", "video": "send_video", "audio": "send_audio"}.get(file_type, "send_document")


def peer_type(peer_id):
    """The Kurigram peer type of a Telethon entity id (marked: a user > 0, a basic group -id, a channel -100…)."""
    if peer_id > 0:
        return "user"
    return "group" if peer_id >= -999999999999 else "supergroup"


def session_user(path=None):
    """The account id in Kurigram's session file (set at login or by migrate), or None: no login there."""
    path = path or SESSION
    if not os.path.isfile(path):
        return None
    try:
        with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as c:
            r = c.execute("SELECT auth_key, user_id FROM sessions").fetchone()
    except sqlite3.Error:
        return None
    return r[1] if r and r[0] and r[1] and r[1] > 0 else None  # MIGRATING: a migrate that did not finish


def session_ready(path=None):
    return session_user(path) is not None


# ---------- Chatwoot ----------

class Chatwoot:
    """Incoming messages through the public client API (inbox identifier only, no token); the owner's phone
    messages through the account API with a dedicated operator user's token (agent role, this inbox only)."""

    def __init__(self, session):
        self.s = session
        self.base = f"{CW_URL}/public/api/v1/inboxes/{INBOX}"

    async def _post(self, url, json_body=None, form=None, headers=None):
        async with self.s.post(url, json=json_body, data=form, headers=headers) as r:
            data = await r.json(content_type=None)
            if r.status >= 300:
                raise RuntimeError(f"chatwoot {urlsplit(url).path.rsplit('/', 1)[-1]}: HTTP {r.status}")
            return data

    async def conversation(self, user):
        """(source_id, conversation display id) for a Telegram user; creates contact/conversation on first use."""
        with db() as c:
            row = c.execute("SELECT * FROM contacts WHERE tg_user_id=?", (user.id,)).fetchone()
        if row is None:
            contact = await self._post(self.base + "/contacts",
                                       {"identifier": f"tg:{user.id}", "name": display_name(user) or f"tg {user.id}"})
            source_id, conv = contact["source_id"], None
        else:
            source_id, conv = row["source_id"], row["conversation_id"]
        if conv is None:
            conv = (await self._post(f"{self.base}/contacts/{source_id}/conversations", {}))["id"]
            self._remember(user.id, source_id, conv)
        return source_id, conv

    def _remember(self, user_id, source_id, conv):
        with db() as c:
            c.execute("INSERT INTO contacts (tg_user_id, source_id, conversation_id) VALUES (?,?,?) "
                      "ON CONFLICT(tg_user_id) DO UPDATE SET source_id=excluded.source_id, "
                      "conversation_id=excluded.conversation_id", (user_id, source_id, conv))

    async def incoming(self, user, text, media=None):
        """A resident's private message (media = (bytes, filename, mime) or None)."""
        source_id, conv = await self.conversation(user)

        def body():
            if media is None:
                return {"json_body": {"content": text}}
            from aiohttp import FormData
            f = FormData()
            if text:
                f.add_field("content", text)
            f.add_field("attachments[]", media[0], filename=media[1], content_type=media[2])
            return {"form": f}

        try:
            await self._post(f"{self.base}/contacts/{source_id}/conversations/{conv}/messages", **body())
        except RuntimeError:
            # The conversation may be gone (deleted in Chatwoot): open a new one once.
            conv = (await self._post(f"{self.base}/contacts/{source_id}/conversations", {}))["id"]
            self._remember(user.id, source_id, conv)
            await self._post(f"{self.base}/contacts/{source_id}/conversations/{conv}/messages", **body())
        return conv

    async def mirror(self, user, text, msg_id):
        """The owner wrote to a resident from their phone: an operator message in the same conversation."""
        _, conv = await self.conversation(user)
        await self._post(f"{CW_URL}/api/v1/accounts/{CW_ACCOUNT}/conversations/{conv}/messages",
                         {"content": text, "message_type": "outgoing", "source_id": f"{MIRROR_PREFIX}{msg_id}"},
                         headers={"api_access_token": OPERATOR_TOKEN})
        return conv

    async def group_message(self, chat_id, title, msg, sender, text):
        """A message of an allowed group into its group conversation, from the author's contact, the conversation
        labelled for group-watcher (the owner's `/salesbot allow` was the decision). Returns
        (Chatwoot message id, conversation display id)."""
        reply_to = cw_msg_of(chat_id, msg.reply_to_message_id) if msg.reply_to_message_id else None
        body = {"group": {"identifier": f"tg:{chat_id}", "name": title or f"tg {chat_id}"},
                "sender": {"identifier": f"tg:{sender.id}", "name": display_name(sender) or f"tg {sender.id}"},
                "content": text, "source_id": f"tg:{chat_id}:{msg.id}", "in_reply_to": reply_to,
                "labels": [WATCH_LABEL]}
        m = await self._post(f"{CW_URL}/api/v1/accounts/{CW_ACCOUNT}/inboxes/{INBOX_ID}/group_messages",
                             {k: v for k, v in body.items() if v is not None},
                             headers={"api_access_token": OPERATOR_TOKEN})
        map_msg(chat_id, msg.id, m["id"])
        return m["id"], m["conversation_id"]

    async def download(self, data_url):
        """Attachment of an outgoing message. Its URL carries FRONTEND_URL's host; fetch it inside the network."""
        u = urlsplit(data_url)
        async with self.s.get(f"{CW_URL}{u.path}" + (f"?{u.query}" if u.query else "")) as r:
            if r.status >= 300:
                raise RuntimeError(f"attachment: HTTP {r.status}")
            if (r.content_length or 0) > MEDIA_MAX:
                raise RuntimeError("attachment too large")
            return await r.read()


# ---------- outgoing pacing (Telegram antispam: PEER_FLOOD / FLOOD_WAIT) ----------

class Pacer:
    def __init__(self):
        self.last = {}
        self.sent = []
        self.lock = asyncio.Lock()

    async def wait(self, chat_id):
        async with self.lock:
            t = time.monotonic()
            self.sent = [x for x in self.sent if t - x < 3600]
            if len(self.sent) >= SEND_MAX_PER_HOUR:
                raise RuntimeError("hourly send limit reached")
            gap = SEND_MIN_INTERVAL - (t - self.last.get(chat_id, -1e9))
            if gap > 0:
                await asyncio.sleep(gap)
            self.last[chat_id] = time.monotonic()
            self.sent.append(time.monotonic())


def typing_seconds(text):
    """How long a person would type it: ~15 characters a second, 1.5 to 6 s."""
    return min(6.0, max(1.5, len(text) / 15))


# ---------- service ----------

async def run():
    from aiohttp import ClientSession, ClientTimeout, web
    from pyrogram import Client, enums, errors, filters, idle, types

    if not (API_ID and API_HASH and INBOX and WEBHOOK_SECRET and CW_ACCOUNT):
        sys.exit("TG_API_ID, TG_API_HASH, CW_ACCOUNT_ID, CW_INBOX_IDENTIFIER and CW_WEBHOOK_SECRET are required "
                 "(bootstrap.py tg-userbot writes the Chatwoot ones)")
    if not session_ready():
        sys.exit("not logged in: run `userbot.py migrate` (the Telethon login) or `userbot.py login` once (SETUP.md)")
    init_db()
    global ME_ID
    ME_ID = session_user()  # before start(): updates are dispatched as soon as it connects
    client = Client(SESSION_NAME, api_id=API_ID, api_hash=API_HASH, workdir=DATA)
    PRIVATE = (enums.ChatType.PRIVATE, enums.ChatType.BOT)
    http = ClientSession(timeout=ClientTimeout(total=60))
    cw = Chatwoot(http)
    pacer = Pacer()
    bridge_sent = SentIds()  # Telegram ids of messages this process sent: not the owner typing on the phone
    outbox = {}  # chat id (a user, or a group: negative) -> queue of Chatwoot messages to send, in order
    group_lock = asyncio.Lock()  # one group message at a time into Chatwoot (a new group opens one conversation)

    async def media_of(msg):
        found = media_of_message(msg)
        if found is None:
            return None
        kind, f, name, mime = found
        if (getattr(f, "file_size", 0) or 0) > MEDIA_MAX:
            log.warning("media of msg %s too large (%s bytes); text only", msg.id, f.file_size)
            return None
        data = await client.download_media(msg, in_memory=True)
        data = data.getvalue() if data is not None else b""
        return (data, name, mime) if data else None

    async def known(user_id):
        """Kurigram resolves a user it has seen; members of allowed groups are cached from the member lists."""
        try:
            await client.resolve_peer(user_id)
        except (KeyError, ValueError, errors.BadRequest):
            with db() as c:
                groups = [r[0] for r in c.execute("SELECT chat_id FROM allowed_chats WHERE kind='group'")]
            for g in groups:
                async for _ in client.get_chat_members(g):
                    pass
            await client.resolve_peer(user_id)

    async def classify(user_id):
        """A member of an allowed group writes to us, or we are to write to them: is their private chat new (a
        lead) or does it have history from before their first group message (the owner's acquaintance)? Asked
        of Telegram once per person; on an error nothing is stored and the chat stays closed for now."""
        if user_id == ME_ID or private_rule(user_id) or allowed(user_id) or not seen_in_allowed_group(user_id):
            return
        first = datetime.strptime(first_group_message_at(user_id), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        try:
            await known(user_id)
            older = [m async for m in client.get_chat_history(user_id, limit=1, offset_date=first)]
        except Exception as e:
            log.warning("classify user=%s failed: %s", user_id, type(e).__name__)
            return
        rule = "personal" if older else "lead"
        set_private_rule(user_id, rule)
        log.info("private chat with group member %s: %s", user_id, rule)

    async def typing(chat_id, seconds):
        """"typing…" for as long as a person would type; Telegram shows one action for about 5 s."""
        end = time.monotonic() + seconds
        while True:
            try:
                await client.send_chat_action(chat_id, enums.ChatAction.TYPING)
            except errors.RPCError as e:  # the text still goes out
                log.info("typing in chat %s: %s", chat_id, type(e).__name__)
            left = end - time.monotonic()
            if left <= 0:
                return
            await asyncio.sleep(min(4.5, left))

    @client.on_message(filters.outgoing & filters.regex(rf"^{CMD}\b"), group=0)
    async def command(_, msg):
        arg = (raw_text(msg).split() + ["", ""])[1].lower()
        private = msg.chat.type in PRIVATE
        kind = "private" if private else "group"
        if arg == "allow":
            allow(msg.chat.id, kind, display_name(msg.chat))
        elif arg == "deny":
            deny(msg.chat.id, private)
        state = "allowed" if (private_allowed(msg.chat.id) if private else allowed(msg.chat.id)) else "not allowed"
        log.info("command %s chat=%s kind=%s -> %s", arg or "?", msg.chat.id, kind, state)
        await msg.delete()
        if arg == "status":
            note = await client.send_message("me", f"salesbot: chat {msg.chat.id} ({kind}) is {state}")
            log.info("status sent to Saved Messages (msg %s)", note.id)

    @client.on_message(group=1)
    async def message(_, msg):
        chat_id = msg.chat.id
        text = raw_text(msg)
        if msg.outgoing and text.startswith(CMD) or chat_id == ME_ID or msg.service:  # Saved Messages: never
            return
        private = msg.chat.type in PRIVATE
        if private and not msg.outgoing:
            await classify(chat_id)
        if not (private_allowed(chat_id) if private else allowed(chat_id)):
            return
        if private:
            if msg.outgoing:
                await mirror(msg, text)
                return
            sender = msg.from_user
            if sender is None or sender.is_bot:
                return
            media = await media_of(msg)
            if not (text or media):
                return
            try:
                conv = await cw.incoming(sender, text, media)
                log.info("private in: user=%s len=%d media=%s -> conversation %s", sender.id, len(text),
                         media[2] if media else "-", conv)
            except Exception as e:
                log.error("private in: user=%s failed: %s", sender.id, e)
            return
        sender = msg.from_user or msg.sender_chat
        title = display_name(msg.chat)
        stored = store_group(chat_id, title, msg, sender)
        log.info("group %s: chat=%s sender=%s len=%d", "out" if msg.outgoing else "in", chat_id,
                 getattr(sender, "id", None), len(text))
        if stored and not msg.outgoing:
            await to_chatwoot(chat_id, title, msg, msg.from_user)

    async def to_chatwoot(chat_id, title, msg, sender):
        """Our own messages are already in Chatwoot (they came from it) or are the owner's from the phone; media
        without a caption, bots and channels posting as the group (no from_user) carry nothing group-watcher reads."""
        text = raw_text(msg)
        if not (OPERATOR_TOKEN and INBOX_ID) or not text or sender is None or sender.is_bot:
            return False
        if iso(msg.date) < bridge_since(chat_id):
            return False
        async with group_lock:
            try:
                mid, conv = await cw.group_message(chat_id, title, msg, sender, text)
            except Exception as e:  # backfill posts it again: it has no msg_map row
                log.error("group to chatwoot: chat=%s msg=%s failed: %s", chat_id, msg.id, e)
                return False
        log.info("group to chatwoot: chat=%s msg=%s -> conversation %s message %s", chat_id, msg.id, conv, mid)
        return True

    def store_group(chat_id, title, msg, sender):
        with db() as c:
            return c.execute(
                "INSERT OR IGNORE INTO group_messages (chat_id, msg_id, chat_title, sender_id, sender_name, "
                "sender_username, sent_at, text, reply_to, has_media) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (chat_id, msg.id, title, getattr(sender, "id", None), display_name(sender),
                 getattr(sender, "username", None), iso(msg.date), raw_text(msg),
                 msg.reply_to_message_id, int(msg.media is not None))).rowcount

    async def backfill():
        """Updates are lost while the service is down or Telegram drops them, and a post to Chatwoot can fail:
        read each allowed group's history since it was allowed, store what is missing and post to Chatwoot what
        never reached it (no msg_map row; Chatwoot dedupes by source_id). At start, then every BACKFILL_EVERY s."""
        while True:
            with db() as c:
                groups = c.execute("SELECT chat_id, title, allowed_at FROM allowed_chats WHERE kind='group'").fetchall()
            for g in groups:
                since = time.mktime(time.strptime(g["allowed_at"], "%Y-%m-%dT%H:%M:%SZ")) - time.timezone
                missing, posted = [], 0
                try:
                    async for msg in client.get_chat_history(g["chat_id"], limit=500):
                        if msg.date.timestamp() < since:
                            break
                        if msg.service or (msg.outgoing and raw_text(msg).startswith(CMD)):
                            continue
                        sender = msg.from_user or msg.sender_chat
                        stored = store_group(g["chat_id"], g["title"], msg, sender)
                        # Our own sends never come back as events: only someone else's message is news.
                        if not msg.outgoing and (stored or cw_msg_of(g["chat_id"], msg.id) is None):
                            missing.append(msg)
                    for msg in reversed(missing):  # oldest first: a reply finds what it answers
                        posted += await to_chatwoot(g["chat_id"], g["title"], msg, msg.from_user)
                except Exception as e:
                    log.error("backfill chat=%s failed: %s", g["chat_id"], type(e).__name__)
                if posted:
                    log.warning("backfill chat=%s: %d messages had not reached Chatwoot, posted", g["chat_id"], posted)
            prune()
            await asyncio.sleep(BACKFILL_EVERY)

    async def mirror(msg, text):
        # An update of our own send may come before send_message returns its id: give it a moment.
        await asyncio.sleep(2)
        if bridge_sent.take(msg.id):
            return
        if not OPERATOR_TOKEN:
            log.info("phone out: user=%s len=%d (not mirrored: no operator token)", msg.chat.id, len(text))
            return
        if not text:
            log.info("phone out: user=%s media without text, not mirrored", msg.chat.id)
            return
        try:
            conv = await cw.mirror(msg.chat, text, msg.id)
            log.info("phone out: user=%s len=%d -> conversation %s", msg.chat.id, len(text), conv)
        except Exception as e:
            log.error("phone out: user=%s failed: %s", msg.chat.id, e)

    async def deliver(user_id, content, attachments):
        await known(user_id)
        await pacer.wait(user_id)
        await client.read_chat_history(user_id)
        await typing(user_id, typing_seconds(content))
        if not attachments:
            bridge_sent.add((await client.send_message(user_id, content)).id)
            return
        for i, a in enumerate(attachments):
            f = io.BytesIO(await cw.download(a["data_url"]))
            f.name = urlsplit(a["data_url"]).path.rsplit("/", 1)[-1] or "file"
            send = getattr(client, send_method(a.get("file_type"), f.name))
            m = await send(user_id, f, caption=content if i == 0 else "")
            bridge_sent.add(m.id)

    async def webhook(request):
        raw = await request.read()
        ts = request.headers.get("X-Chatwoot-Timestamp", "")
        sig = request.headers.get("X-Chatwoot-Signature", "")
        want = "sha256=" + hmac.new(WEBHOOK_SECRET.encode(), f"{ts}.".encode() + raw, hashlib.sha256).hexdigest()
        if not (ts.isdigit() and abs(time.time() - int(ts)) <= WEBHOOK_MAX_SKEW and hmac.compare_digest(sig, want)):
            log.warning("webhook: bad signature")
            return web.Response(status=401)
        p = json.loads(raw or b"{}")
        if p.get("event") != "message_created" or p.get("message_type") != "outgoing" or p.get("private"):
            return web.Response(status=200)
        if str(p.get("source_id") or "").startswith(MIRROR_PREFIX):
            return web.Response(status=200)  # came from Telegram in the first place
        delivery = request.headers.get("X-Chatwoot-Delivery") or f"msg:{p.get('id')}"
        with db() as c:
            if c.execute("INSERT OR IGNORE INTO deliveries VALUES (?,?)", (delivery, now_iso())).rowcount == 0:
                return web.Response(status=200)
        ident = ((p.get("conversation") or {}).get("meta") or {}).get("sender", {}).get("identifier") or ""
        target = tg_identifier(ident)
        if target is None:
            log.warning("webhook: message %s has no tg contact", p.get("id"))
            return web.Response(status=200)
        content = (p.get("content") or "").strip()
        if target < 0:  # a group conversation: group-watcher answers in the group
            if not allowed(target):
                log.warning("webhook: group %s is not allowed; message %s not sent", target, p.get("id"))
            elif content:
                queue_for(target).put_nowait((p, content, [], False))
            return web.Response(status=200)
        user_id = target
        await classify(user_id)
        first_contact = not private_allowed(user_id)
        if first_contact and (not seen_in_allowed_group(user_id) or private_rule(user_id) != "lead"):
            log.warning("webhook: user %s is not an allowed chat nor a new contact from an allowed group (%s); "
                        "not sent", user_id, private_rule(user_id) or "no group")
            return web.Response(status=200)
        attachments = [a for a in (p.get("attachments") or []) if a.get("data_url")]
        if not (content or attachments):
            return web.Response(status=200)
        queue_for(user_id).put_nowait((p, content, attachments, first_contact))
        return web.Response(status=200)

    def queue_for(chat_id):
        """Typing takes seconds: Chatwoot is answered at once, and each chat's messages go out in order."""
        if chat_id not in outbox:
            outbox[chat_id] = asyncio.Queue()
            asyncio.create_task(sender_loop(chat_id, outbox[chat_id]))
        return outbox[chat_id]

    async def sender_loop(chat_id, q):
        while True:
            item = await q.get()
            try:
                await (send_group(chat_id, item[0], item[1]) if chat_id < 0 else send_one(chat_id, *item))
            except Exception as e:  # never let one message stop the chat's queue
                log.error("%s out: chat=%s failed: %s", "group" if chat_id < 0 else "private", chat_id,
                          type(e).__name__)

    async def send_group(chat_id, p, content):
        attrs = p.get("content_attributes") or {}
        if isinstance(attrs, str):
            try:
                attrs = json.loads(attrs)
            except ValueError:
                attrs = {}
        quoted = str(attrs.get("in_reply_to") or "")
        reply_to = tg_msg_of(chat_id, int(quoted)) if quoted.isdigit() else None
        try:
            await pacer.wait(chat_id)
            await typing(chat_id, typing_seconds(content))
            m = await client.send_message(chat_id, content, reply_parameters=types.ReplyParameters(
                message_id=reply_to) if reply_to else None)
        except errors.FloodWait as e:
            log.error("group out: FLOOD_WAIT %ss (chat %s), message %s not sent", e.value, chat_id, p.get("id"))
            return
        bridge_sent.add(m.id)
        map_msg(chat_id, m.id, p["id"])  # a reply to our answer continues the thread in Chatwoot
        log.info("group out: chat=%s len=%d reply_to=%s -> msg %s", chat_id, len(content), reply_to or "-", m.id)

    async def send_one(user_id, p, content, attachments, first_contact):
        try:
            await deliver(user_id, content, attachments)
        except errors.FloodWait as e:
            log.error("private out: FLOOD_WAIT %ss (user %s), message %s not sent", e.value, user_id, p.get("id"))
            return
        except (errors.PeerFlood, errors.UserPrivacyRestricted) as e:
            log.error("private out: user=%s refused by Telegram: %s", user_id, type(e).__name__)
            return
        if first_contact:
            allow(user_id, "outreach", "")
        # The person's answer belongs where we wrote last: an offer of group-watcher opens a conversation of its own,
        # and the seller must see it there (with the offer), not in an older or a new one.
        conv, src = (p.get("conversation") or {}).get("id"), contact_source(p)
        if conv and src:
            cw._remember(user_id, src, conv)
        log.info("private out: user=%s len=%d attachments=%d%s", user_id, len(content), len(attachments),
                 " (first contact)" if first_contact else "")

    async def healthz(_):
        up = bool(client.is_connected)
        return web.Response(text="ok" if up else "telegram disconnected", status=200 if up else 503)

    await client.start()
    me = client.me
    if me.id != ME_ID:
        sys.exit(f"session file says account {ME_ID}, Telegram says {me.id}: log in again")
    log.info("account id=%s username=%s; phone mirror %s; groups to Chatwoot %s", me.id,
             "@" + me.username if me.username else "-", "on" if OPERATOR_TOKEN else "off (no CW_OPERATOR_TOKEN)",
             "on" if OPERATOR_TOKEN and INBOX_ID else "off (no CW_OPERATOR_TOKEN or CW_INBOX_ID)")
    app = web.Application(client_max_size=1 << 20)
    app.router.add_post("/chatwoot", webhook)
    app.router.add_get("/healthz", healthz)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", 8080).start()
    log.info("listening :8080; %d allowed chats", len(db().execute("SELECT 1 FROM allowed_chats").fetchall()))
    asyncio.create_task(backfill())
    try:
        await idle()  # until SIGTERM (docker stop) or SIGINT
    finally:
        await runner.cleanup()
        await http.close()
        await client.stop()


async def login():
    from pyrogram import Client
    if not (API_ID and API_HASH):
        sys.exit("TG_API_ID and TG_API_HASH are required")
    os.umask(0o077)
    client = Client(SESSION_NAME, api_id=API_ID, api_hash=API_HASH, workdir=DATA)
    await client.start()  # asks for phone, code and 2FA password on the terminal
    me = client.me
    print(f"logged in: id={me.id} username={'@' + me.username if me.username else '-'}")
    await client.stop()


def telethon_login(path=None):
    """(dc_id, auth_key, [(peer id, access hash, type, phone)]) of a Telethon session file, read only."""
    with sqlite3.connect(f"file:{path or TELETHON_SESSION}?mode=ro", uri=True) as c:
        r = c.execute("SELECT dc_id, auth_key FROM sessions").fetchone()
        if not (r and r[1]):
            raise ValueError("the Telethon session has no login")
        peers = [(pid, h, peer_type(pid), str(phone) if phone else None)
                 for pid, h, phone in c.execute("SELECT id, hash, phone FROM entities")]
    return r[0], bytes(r[1]), peers


async def migrate():
    """Carry the Telethon login over to Kurigram: the same account and authorization (no new code, no new device in
    the account's session list), plus the users and groups Telethon had cached. The Telethon service must be
    stopped first: one authorization must not run in two clients. Its file stays for a rollback."""
    from pathlib import Path
    from pyrogram import Client
    from pyrogram.storage import SQLiteStorage
    from pyrogram.storage.sqlite_storage import PROD
    if not (API_ID and API_HASH):
        sys.exit("TG_API_ID and TG_API_HASH are required")
    if session_ready():
        sys.exit(f"{SESSION} already holds a login: nothing to do")
    # else an earlier attempt that did not finish (the connection dropped, the key failed): start over
    if not os.path.isfile(TELETHON_SESSION):
        sys.exit(f"no {TELETHON_SESSION}: log in with `userbot.py login` instead")
    os.umask(0o077)
    dc, key, peers = telethon_login()
    for f in (SESSION, SESSION + "-journal"):
        if os.path.exists(f):
            os.remove(f)
    st = SQLiteStorage(SESSION_NAME, workdir=Path(DATA))
    await st.open()
    await st.dc_id(dc)
    await st.server_address(PROD[dc])
    await st.port(443)
    await st.api_id(API_ID)
    await st.test_mode(False)
    await st.auth_key(key)
    await st.date(0)
    await st.user_id(MIGRATING)  # Kurigram starts without a login prompt when it is set; the real id below
    await st.is_bot(False)
    await st.update_peers(peers)
    await st.save()
    await st.close()
    client = Client(SESSION_NAME, api_id=API_ID, api_hash=API_HASH, workdir=DATA, no_updates=True)
    try:
        await client.start()
    except Exception:
        os.remove(SESSION)  # the key did not work: leave nothing that looks like a login
        raise
    me = client.me
    await client.storage.user_id(me.id)
    await client.storage.save()
    await client.stop()
    print(f"migrated: id={me.id} username={'@' + me.username if me.username else '-'}, {len(peers)} cached peers; "
          f"{TELETHON_SESSION} kept for a rollback")


if __name__ == "__main__":
    cmd = sys.argv[1:2]
    asyncio.run(login() if cmd == ["login"] else migrate() if cmd == ["migrate"] else run())
