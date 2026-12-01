#!/usr/bin/env python3
"""Offline tests of tg-userbot's chat rules and message mapping (no Telegram, no Chatwoot): python3 -I test_userbot.py"""
import os, sqlite3, sys, tempfile, time, unittest
from datetime import datetime, timezone
from types import SimpleNamespace as NS

os.environ["DATA_DIR"] = tempfile.mkdtemp()
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import userbot as u  # noqa: E402


class Rules(unittest.TestCase):
    def setUp(self):
        for f in ("userbot.db", "userbot.db-wal", "userbot.db-shm"):
            try:
                os.remove(os.path.join(u.DATA, f))
            except FileNotFoundError:
                pass
        u.init_db()

    def group_msg(self, chat, sender, msg_id=1):
        with u.db() as c:
            c.execute("INSERT INTO group_messages (chat_id, msg_id, sender_id, sent_at, text) VALUES (?,?,?,?,?)",
                      (chat, msg_id, sender, u.now_iso(), "x"))

    def test_identifier(self):
        self.assertEqual(u.tg_identifier("tg:123"), 123)
        self.assertEqual(u.tg_identifier("tg:-1001234"), -1001234)
        for bad in ("", "tg:", "tg:abc", "wa:123", "tg:12-3"):
            self.assertIsNone(u.tg_identifier(bad), bad)

    def test_private_allowed_by_group(self):
        self.assertFalse(u.private_allowed(42), "default deny")
        self.group_msg(-100, 42)
        self.assertFalse(u.private_allowed(42), "a group that is not allowed does not count")
        u.allow(-100, "group", "Дом 5")
        self.assertTrue(u.seen_in_allowed_group(42))
        self.assertFalse(u.private_allowed(42), "not classified yet: closed")
        u.set_private_rule(42, "lead")
        self.assertTrue(u.private_allowed(42), "a new chat that began through the allowed group")
        self.assertFalse(u.private_allowed(43))
        u.allow(43, "private", "")
        self.assertTrue(u.private_allowed(43), "allowed by the owner")

    def test_personal_chat_stays_closed(self):
        u.allow(-100, "group", "Дом 5")
        self.group_msg(-100, 44)
        u.set_private_rule(44, "personal")
        self.assertFalse(u.private_allowed(44), "the owner's acquaintance: older history")
        u.allow(44, "private", "")
        self.assertTrue(u.private_allowed(44), "until the owner allows it")

    def test_deny_wins_over_group(self):
        u.allow(-100, "group", "Дом 5")
        self.group_msg(-100, 45)
        u.set_private_rule(45, "lead")
        u.deny(45, private=True)
        self.assertFalse(u.private_allowed(45), "the owner's deny")
        u.set_private_rule(45, "lead")
        self.assertFalse(u.private_allowed(45), "a later classification does not undo it")
        u.allow(45, "private", "")
        self.assertTrue(u.private_allowed(45), "allow again")

    def test_saved_messages_never(self):
        u.ME_ID = 7
        try:
            u.allow(-100, "group", "Дом 5")
            self.group_msg(-100, 7)  # the account's own answer in the group
            u.set_private_rule(7, "lead")
            self.assertFalse(u.seen_in_allowed_group(7))
            self.assertFalse(u.private_allowed(7))
        finally:
            u.ME_ID = None

    def test_bridge_since(self):
        first = u.bridge_since(-200)
        time.sleep(1.1)
        self.assertEqual(u.bridge_since(-200), first, "a group's start does not move")
        u.allow(-200, "group", "Дом 7")
        self.assertGreater(u.bridge_since(-200), first, "allowing again starts the bridge again")

    def test_contact_source(self):
        gid = {"conversation": {"id": 13, "contact_inbox": "#<GlobalID gid://chatwoot/ContactInbox/16>",
                                "messages": [{"conversation": {"contact_inbox": {"source_id": "tg:42"}}}]}}
        self.assertEqual(u.contact_source(gid), "tg:42", "the GlobalID string is skipped")
        self.assertEqual(u.contact_source({"conversation": {"contact_inbox": {"source_id": "abc"}}}), "abc")
        self.assertIsNone(u.contact_source({"conversation": {"messages": []}}))

    def test_msg_map(self):
        u.map_msg(-100, 7, 501)
        u.map_msg(-100, 8, 502)
        self.assertEqual(u.cw_msg_of(-100, 7), 501)
        self.assertEqual(u.tg_msg_of(-100, 502), 8)
        self.assertIsNone(u.cw_msg_of(-101, 7), "per group")
        self.assertIsNone(u.tg_msg_of(-100, 999))


class Housekeeping(unittest.TestCase):
    def test_sent_ids_are_bounded(self):
        ids = u.SentIds()
        for i in range(u.SentIds.CAP + 10):
            ids.add(i)
        self.assertEqual(len(ids.ids), u.SentIds.CAP, "oldest dropped")
        self.assertNotIn(0, ids)
        self.assertTrue(ids.take(u.SentIds.CAP + 9))
        self.assertFalse(ids.take(u.SentIds.CAP + 9), "taken once: the echo comes back once")

    def test_old_deliveries_pruned(self):
        u.init_db()
        with u.db() as c:
            c.execute("INSERT INTO deliveries VALUES ('old', '2020-01-01T00:00:00Z')")
            c.execute("INSERT INTO deliveries VALUES ('new', ?)", (u.now_iso(),))
        u.prune()
        with u.db() as c:
            self.assertEqual([r[0] for r in c.execute("SELECT delivery_id FROM deliveries")], ["new"])


class Kurigram(unittest.TestCase):
    """What the bridge takes from Kurigram's objects, on stand-ins with the same attributes."""

    def test_iso_is_utc(self):
        dt = datetime(2026, 12, 1, 9, 30, tzinfo=timezone.utc)
        self.assertEqual(u.iso(dt), "2026-12-01T09:30:00Z")
        local = datetime.fromtimestamp(dt.timestamp())  # Kurigram's naive local datetime of the same moment
        self.assertEqual(u.iso(local), "2026-12-01T09:30:00Z")

    def test_raw_text(self):
        self.assertEqual(u.raw_text(NS(text="Привет", caption=None)), "Привет")
        self.assertEqual(u.raw_text(NS(text=None, caption="фото счётчика")), "фото счётчика")
        self.assertEqual(u.raw_text(NS(text=None, caption=None)), "")
        self.assertIs(type(u.raw_text(NS(text=type("Str", (str,), {})("x"), caption=None))), str, "plain str for sqlite")

    def msg(self, **kw):
        base = {k: None for k, _, _ in u.MEDIA_KINDS}
        base.update(kw)
        return NS(**base)

    def test_media_of_message(self):
        self.assertIsNone(u.media_of_message(self.msg()), "text or a link preview: nothing to attach")
        kind, _, name, mime = u.media_of_message(self.msg(voice=NS(file_size=10, mime_type="audio/ogg")))
        self.assertEqual((kind, name, mime), ("voice", "voice.ogg", "audio/ogg"))
        kind, _, name, mime = u.media_of_message(self.msg(photo=NS(file_size=10)))
        self.assertEqual((kind, name, mime), ("photo", "photo.jpg", "image/jpeg"), "a photo has no mime or name")
        kind, _, name, mime = u.media_of_message(self.msg(document=NS(file_name="акт.pdf", mime_type="application/pdf")))
        self.assertEqual((kind, name, mime), ("document", "акт.pdf", "application/pdf"))

    def test_send_method(self):
        self.assertEqual(u.send_method("audio", "voice.ogg"), "send_voice")
        self.assertEqual(u.send_method("audio", "song.mp3"), "send_audio")
        self.assertEqual(u.send_method("image", "a.png"), "send_photo")
        self.assertEqual(u.send_method("video", "a.mp4"), "send_video")
        self.assertEqual(u.send_method("file", "a.pdf"), "send_document")
        self.assertEqual(u.send_method(None, "x"), "send_document")

    def test_peer_type(self):
        self.assertEqual(u.peer_type(42), "user")
        self.assertEqual(u.peer_type(-4012345678), "group", "a basic group")
        self.assertEqual(u.peer_type(-1001234567890), "supergroup")


class Migrate(unittest.TestCase):
    """The Telethon login is read as it is; Kurigram's session file counts as a login only with an account id."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def telethon(self, key=b"k" * 256):
        path = os.path.join(self.dir, "userbot.session")
        with sqlite3.connect(path) as c:
            c.execute("CREATE TABLE sessions (dc_id integer primary key, server_address text, port integer, "
                      "auth_key blob, takeout_id integer)")
            c.execute("INSERT INTO sessions VALUES (2, '149.154.167.51', 443, ?, NULL)", (key,))
            c.execute("CREATE TABLE entities (id integer primary key, hash integer not null, username text, "
                      "phone integer, name text, date integer)")
            c.executemany("INSERT INTO entities VALUES (?,?,?,?,?,?)",
                          [(42, 111, "resident", 77010000000, "Айгерим", 0), (-1001234567890, 222, None, None, "Дом 5", 0),
                           (-4012345678, 0, None, None, "Подъезд 2", 0)])
        return path

    def test_reads_login_and_peers(self):
        dc, key, peers = u.telethon_login(self.telethon())
        self.assertEqual((dc, key), (2, b"k" * 256))
        self.assertIn((42, 111, "user", "77010000000"), peers)
        self.assertIn((-1001234567890, 222, "supergroup", None), peers)
        self.assertIn((-4012345678, 0, "group", None), peers)

    def test_no_login_in_telethon_file(self):
        with self.assertRaises(ValueError):
            u.telethon_login(self.telethon(key=b""))

    def kurigram(self, user_id):
        path = os.path.join(tempfile.mkdtemp(dir=self.dir), "kurigram.session")
        with sqlite3.connect(path) as c:
            c.execute("CREATE TABLE sessions (dc_id INTEGER PRIMARY KEY, server_address TEXT, port INTEGER, "
                      "api_id INTEGER, test_mode INTEGER, auth_key BLOB, date INTEGER NOT NULL, user_id INTEGER, "
                      "is_bot INTEGER)")
            c.execute("INSERT INTO sessions VALUES (2, '149.154.167.51', 443, 1, 0, ?, 0, ?, 0)", (b"k" * 256, user_id))
        return path

    def test_session_user(self):
        self.assertIsNone(u.session_user(os.path.join(self.dir, "none.session")))
        self.assertEqual(u.session_user(self.kurigram(555)), 555)
        self.assertFalse(u.session_ready(self.kurigram(None)), "an unfinished login is no login")
        self.assertFalse(u.session_ready(self.kurigram(u.MIGRATING)), "nor a migrate that did not finish")


if __name__ == "__main__":
    unittest.main()
