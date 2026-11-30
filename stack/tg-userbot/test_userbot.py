#!/usr/bin/env python3
"""Offline tests of tg-userbot's chat rules and message mapping (no Telegram, no Chatwoot): python3 -I test_userbot.py"""
import os, sys, tempfile, time, unittest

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


if __name__ == "__main__":
    unittest.main()
