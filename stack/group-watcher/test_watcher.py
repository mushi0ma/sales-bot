#!/usr/bin/env python3
"""Offline tests of group-watcher's pure logic (no Chatwoot, no LLM): python3 -I test_watcher.py"""
import hashlib, hmac, json, os, sys, tempfile, time, unittest
from datetime import datetime, timezone

os.environ.setdefault("DB_PATH", os.path.join(tempfile.mkdtemp(), "t.db"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import watcher as w  # noqa: E402


def utc(h, m=0):  # local hour h in UTC+5
    return datetime(2026, 11, 24, (h - 5) % 24, m, tzinfo=timezone.utc)


NEED = {"confidence": 0.9}


class Logic(unittest.TestCase):
    def test_signature(self):
        raw, ts = b'{"a":1}', str(int(time.time()))
        sig = "sha256=" + hmac.new(b"s3", ts.encode() + b"." + raw, hashlib.sha256).hexdigest()
        self.assertTrue(w.verify_signature("s3", ts, sig, raw))
        self.assertFalse(w.verify_signature("s3", ts, sig, raw + b" "))
        self.assertFalse(w.verify_signature("", ts, sig, raw), "no secret configured must refuse")
        self.assertFalse(w.verify_signature("s3", str(int(time.time()) - 3600), sig, raw), "stale timestamp")

    def test_stop_words(self):
        for t in ["стоп", " Стоп! ", "тоқта", "STOP", "отписаться."]:
            self.assertTrue(w.is_stop(t), t)
        for t in ["стоп-кран сломан", "не стоп", ""]:
            self.assertFalse(w.is_stop(t), t)

    def test_prefilter(self):
        self.assertIn("debt_collection", w.prefilter("Половина дома не платит взносы"))
        self.assertIn("dispatcher", w.prefilter("Лифт үш күннен бері істемейді"))
        self.assertEqual(w.prefilter("Доброе утро, соседи!"), [])
        self.assertEqual(w.prefilter("лифт"), [], "too short to judge")

    def test_prefilter_kazakh_set(self):
        """Every labelled Kazakh need (Cyrillic, Kazakh in Russian letters, Latin) reaches the model as its own
        service: a house problem in Kazakh is often "X жоқ" or a verb, with no noun of a breakage in it."""
        here = os.path.dirname(os.path.abspath(__file__))
        samples = json.load(open(os.path.join(here, "samples-kk.json"), encoding="utf-8"))
        need = [s for s in samples if s["expect"]]
        self.assertGreaterEqual(len(need), 40)
        for s in need:
            self.assertIn(s["expect"], w.prefilter(s["text"]), f"#{s['id']} {s['text']}")
        for t in ("Қайырлы таң, көршілер!", "Бүгін кешке футбол ойнаймыз, кім барады?"):
            self.assertEqual(w.prefilter(t), [], t)

    def test_quiet_hours(self):
        self.assertTrue(w.in_quiet_hours(utc(22)))
        self.assertTrue(w.in_quiet_hours(utc(3)))
        self.assertFalse(w.in_quiet_hours(utc(9)))
        self.assertFalse(w.in_quiet_hours(utc(20, 59)))

    def test_decide_order(self):
        d = lambda **k: w.decide(NEED, utc(12), **{"mode": "auto", "opted_out": False, "last_offer_at": None,
                                                    "sent_today": 0, **k})
        self.assertEqual(d(), ("send", ""))
        self.assertEqual(d(opted_out=True, mode="approve"), ("skipped", "optout"))
        self.assertEqual(d(last_offer_at=utc(12).timestamp() - 86400), ("skipped", "cooldown"))
        self.assertEqual(d(last_offer_at=utc(12).timestamp() - 8 * 86400), ("send", ""))
        self.assertEqual(d(sent_today=w.DAILY_SEND_CAP), ("skipped", "daily_cap"))
        self.assertEqual(d(mode="approve"), ("awaiting", ""))
        self.assertEqual(d(mode="dry"), ("skipped", "dry_run"))
        self.assertEqual(w.decide(NEED, utc(23), mode="auto", opted_out=False, last_offer_at=None, sent_today=0),
                         ("held", "quiet_hours"))
        self.assertEqual(w.decide({"confidence": 0.5}, utc(12), mode="auto", opted_out=False, last_offer_at=None,
                                  sent_today=0), ("skipped", "low_confidence"))

    def test_tester_policy(self):
        d = lambda **k: w.decide(NEED, k.pop("at", utc(12)), **{"mode": "auto", "opted_out": False,
                                                                 "last_offer_at": None, "sent_today": 0, **k})
        hour_ago = utc(12).timestamp() - 3600
        self.assertEqual(d(last_offer_at=hour_ago), ("skipped", "cooldown"), "a resident: 7 days")
        self.assertEqual(d(last_offer_at=hour_ago, tester=True), ("send", ""), "a tester: 30 minutes")
        self.assertEqual(d(last_offer_at=utc(12).timestamp() - 600, tester=True), ("skipped", "cooldown"))
        self.assertEqual(d(at=utc(22)), ("held", "quiet_hours"))
        self.assertEqual(d(at=utc(22), tester=True), ("send", ""), "testers until 23:00")
        self.assertEqual(d(at=utc(23, 30), tester=True), ("held", "quiet_hours"))
        self.assertEqual(d(at=utc(8), tester=True), ("send", ""))
        self.assertEqual(d(opted_out=True, tester=True), ("skipped", "optout"), "«стоп» still wins")

    def test_prompt_has_no_names(self):
        rows = [{"id": 1, "contact_id": 77, "text": "лифт не работает"}, {"id": 2, "contact_id": 78, "text": "у нас тоже"}]
        system, user = w.build_prompt([], rows)
        self.assertIn("1 NEW A: лифт не работает", user)
        self.assertIn("2 NEW B: у нас тоже", user)

    def test_parse_needs(self):
        rows = [{"id": 5, "text": "Половина дома не платит взносы"}, {"id": 6, "text": "привет"}]
        out = w.parse_needs(json.dumps({"needs": [
            {"message_id": 5, "service": "debt_collection", "confidence": 1.4, "quote": "выдумка", "lang": "ru"},
            {"message_id": 5, "service": "dispatcher", "confidence": 0.9, "quote": "", "lang": "ru"},
            {"message_id": 9, "service": "dispatcher", "confidence": 0.9, "quote": "", "lang": "ru"},
            {"message_id": 6, "service": "no_such", "confidence": 0.9, "quote": "", "lang": "ru"}]}), rows)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["confidence"], 1.0)
        self.assertEqual(out[0]["quote"], "Половина дома не платит взносы", "a quote not in the text is replaced")
        self.assertEqual(w.parse_needs("not json", rows), [])

    def test_offer_text(self):
        t = w.offer_text({"service": "debt_collection", "author": "Айгуль Б.", "group_name": "ЖК Тест",
                          "quote": "не платят"})
        self.assertTrue(t.startswith("Здравствуйте, Айгуль!"))
        self.assertIn("https://eknot.me/services/debt_collection", t)
        self.assertIn("«стоп»", t)
        self.assertTrue(w.offer_text({"service": "payments", "author": "+77001234567", "quote": "x"})
                        .startswith("Здравствуйте! "), "a phone is not a name")

    def test_choose_path(self):
        self.assertEqual(w.choose_path(7, "B", 0), "A", "no cloud inbox: always A")
        self.assertEqual(w.choose_path(7, "A", 5), "A")
        self.assertEqual(w.choose_path(8, "B", 5), "B")
        self.assertEqual([w.choose_path(i, "SPLIT", 5) for i in (7, 8, 7)], ["B", "A", "B"], "stable per contact")
        old, w.TG_INBOX_ID = w.TG_INBOX_ID, 9
        try:
            self.assertEqual(w.choose_path(7, "B", 5, inbox_id=9), "A", "a Telegram group: private in Telegram")
            self.assertEqual(w.choose_path(7, "B", 5, inbox_id=4), "B")
            self.assertEqual(w.channel_of(9), {"channel": "telegram"})
            self.assertEqual(w.channel_of(4), {})
        finally:
            w.TG_INBOX_ID = old
        self.assertEqual(w.channel_of(0), {}, "no Telegram inbox configured")

    def test_offer_template(self):
        n = {"service": "dispatcher", "author": "Айгерим Б.", "lang": "kk", "quote": "лифт"}
        m = w.offer_template(n)
        tp = m["template_params"]
        self.assertEqual((tp["name"], tp["language"]), (w.TEMPLATES["kk"], "kk"))
        self.assertEqual(tp["processed_params"]["body"]["1"], "Айгерим")
        self.assertIn(w.CATALOG["dispatcher"]["url"], m["content"])
        self.assertNotIn("{", m["content"])
        n.update(author="+77001234567", lang="ru")
        self.assertEqual(w.offer_template(n)["template_params"]["processed_params"]["body"]["1"], "сосед")


class Portrait(unittest.TestCase):
    P = w.portraitmod

    def test_rating(self):
        score, tier, why = self.P.rating({"stated_role": "CHAIRMAN", "needs": 1, "recent_need": True, "replied": True,
                                          "apartments": True, "interests": 1})
        self.assertEqual(score, 35 + 8 + 6 + 15 + 5 + 10 + 4)
        self.assertEqual(tier, "HOT")
        self.assertEqual(sum(p for p, _ in why), score, "every point has its reason")
        self.assertEqual(self.P.rating({"guessed_role": "CHAIRMAN", "needs": 5})[0], 17 + 24, "a guess is half; "
                         "needs are capped")
        self.assertEqual(self.P.rating({"stated_role": "TENANT", "conflict": True})[:2], (0, "COLD"), "never below 0")
        self.assertEqual(self.P.rating({"opted_out": True, "stated_role": "CHAIRMAN", "needs": 3})[:2], (0, "COLD"))
        self.assertEqual(self.P.rating({"stated_role": "OWNER", "needs": 2, "interests": 1})[1], "WARM")

    def test_normalize(self):
        p = self.P.normalize({"role_guess": "KING", "topics": [{"topic": "elevator", "count": 2},
                                                               {"topic": "elevator", "count": 5},
                                                               {"topic": "religion", "count": 9}],
                              "stance": "?", "activity": ["ASKS", "ASKS", "HACKS"],
                              "interests": [{"service": "online_voting", "why": "собрание"},
                                            {"service": "online_voting", "why": "дубль"},
                                            {"service": "nope", "why": ""}],
                              "style": {"length": "LONG"}, "summary": "x" * 900}, {"online_voting"})
        self.assertEqual(p["role_guess"], "UNKNOWN")
        self.assertEqual(p["topics"], [{"topic": "elevator", "count": 5}], "unknown topics dropped")
        self.assertEqual(p["stance"], "NEUTRAL")
        self.assertEqual(p["activity"], ["ASKS"])
        self.assertEqual([i["service"] for i in p["interests"]], ["online_voting"])
        self.assertEqual(p["style"], {"length": "SHORT", "formal": False, "language": "ru"})
        self.assertEqual(len(p["summary"]), 600)
        text = self.P.line(p, 41, "WARM", [(8, "потребностей в группах: 1")])
        self.assertTrue(text.startswith("Рейтинг 41/100 (тёплый): потребностей в группах: 1 +8"))
        self.assertIn("**Рейтинг покупателя:** 41 из 100, тёплый",
                      self.P.markdown(p, 41, "WARM", [(8, "x")], list(w.CATALOG.values())))

    def test_build_due_and_forget(self):
        now = time.time()
        for i, t in enumerate(["Лифт опять не работает", "Кто знает, когда собрание?", "Лифт третий день стоит"]):
            w.x("INSERT INTO messages (id, conv_id, inbox_id, group_name, contact_id, author, text, created_at, state) "
                "VALUES (?,?,?,?,?,?,?,?,'done')", (7000 + i, 50, 2, "ЖК Тест", 91, "Гульнар", t, now - 100 + i))
        w.x("INSERT OR IGNORE INTO testers (contact_id, at) VALUES (91, 0)")
        events, attrs, seen = [], [], {}

        class Fake:
            def emit(self, type, contact_id, data=None, **kw):
                events.append((type, contact_id, data))

        def cw(method, path, body=None):
            if method == "PATCH":
                attrs.append(body["custom_attributes"])
            return 200, {"payload": []}

        def call(system, user, schema, model=None):
            seen["user"], seen["system"] = user, system
            return json.dumps({"role_guess": "OWNER", "role_evidence": "моя квартира", "topics": [
                {"topic": "elevator", "count": 2}, {"topic": "meeting", "count": 1}], "stance": "CRITICAL",
                "activity": ["COMPLAINS", "ASKS"], "style": {"length": "SHORT", "formal": False, "language": "ru"},
                "interests": [{"service": "online_voting", "why": "спрашивал о собрании"}],
                "approach": "Коротко, начать с лифта.", "summary": "Собственник, жалуется на лифт."})

        old = (w.EVENTS, w.cw, w.llm_json)
        w.EVENTS, w.cw, w.llm_json = Fake(), cw, call
        try:
            self.assertIn(91, w.portrait_due(now))
            p, score, tier, why = w.build_portrait(91)
            self.assertIn("Лифт третий день стоит", seen["user"])
            self.assertIn("online_voting", seen["system"], "the catalog is in the prompt")
            self.assertEqual(score, 5 + 4, "a guessed owner (half of 10) and one fitting service")
            self.assertNotIn(91, w.portrait_due(now), "nothing new, and read just now")
            self.assertNotIn(91, w.portrait_due(now + 7 * 3600), "nothing new even later")
            w.x("INSERT INTO messages (id, conv_id, inbox_id, contact_id, author, text, created_at, state) "
                "VALUES (7010, 50, 2, 91, 'Гульнар', 'Лифт починили?', ?, 'done')", (now,))
            self.assertNotIn(91, w.portrait_due(now + 3600), "not more often than PORTRAIT_MIN_HOURS")
            self.assertIn(91, w.portrait_due(now + 7 * 3600))
            w.build_portrait(91)
            self.assertIn("Прежний портрет", seen["user"])
            self.assertNotIn("Лифт опять не работает", seen["user"], "only what is new")
            self.assertIn("Лифт починили?", seen["user"])
        finally:
            w.EVENTS, w.cw, w.llm_json = old
        self.assertEqual([e[0] for e in events], ["portrait.updated"] * 2)
        self.assertEqual(events[0][2]["score"], 9)
        self.assertTrue(attrs[0][w.PORTRAIT_ATTR].startswith("Рейтинг 9/100 (холодный)"))
        old = w.cw
        w.cw = lambda method, path, body=None: (200, {})
        try:
            w.forget_profile(91)
        finally:
            w.cw = old
        self.assertFalse(w.q("SELECT 1 FROM portraits WHERE contact_id=91"), "«стоп» deletes the portrait")
        w.x("DELETE FROM messages WHERE contact_id=91")
        w.x("DELETE FROM testers WHERE contact_id=91")


class Hints(unittest.TestCase):
    H = w.hintsmod

    def test_prior_and_tiers(self):
        sig = {"stated_role": "CHAIRMAN", "guessed_role": "OWNER", "needs": 1, "replied": True, "apartments": True}
        self.assertEqual(w.portraitmod.prior(sig), 5 + 8, "only what the groups show: a guessed owner, one need")
        self.assertEqual([w.portraitmod.tier_of(x) for x in (None, 0, 30, 60)], [None, "COLD", "WARM", "HOT"])

    def test_draft_is_checked(self):
        hint = self.H.normalize({"say": "Менеджер свяжется с вами в ближайшее время. Тариф стоит 999 999 тенге. "
                                        "Подскажите, сколько квартир?", "why": "w", "avoid": "a", "next_step": "n"})
        out, cut = self.H.checked(hint, w.dialog_check.guard, w.catalog_sums(), "", "DECIDER")
        self.assertNotIn("ближайшее", out["say"])
        self.assertNotIn("999 999", out["say"])
        self.assertIn("сколько квартир", out["say"])
        self.assertEqual(len(cut), 2)
        text = self.H.note_text(out, "ask", 72, "горячий", cut)
        self.assertTrue(text.startswith("💡 Подсказка оператору (оператор попросил подсказку), рейтинг 72/100"))
        self.assertIn("Из черновика убрано проверкой", text)
        t = self.H.Throttle(600)
        self.assertTrue(t.ok("k", 1000))
        self.assertFalse(t.ok("k", 1500))
        self.assertTrue(t.ok("k", 1700))

    def test_send_hint(self):
        posted = []

        def cw(method, path, body=None):
            if method == "POST":
                posted.append((path, body))
            if path.endswith("/messages"):
                return 200, {"payload": [{"id": 1, "message_type": 0, "content": "Сколько стоит голосование?"}]}
            return 200, {"custom_attributes": {w.NEXT_ATTR: "HANDOFF: Расчёт: 25 000 тенге."}}

        call = lambda system, user, schema, model=None: json.dumps(  # noqa: E731
            {"say": "Для вашего дома 25 000 тенге за голосование. Удобно, если менеджер позвонит?",
             "why": "спрашивал цену", "avoid": "не давить", "next_step": "договориться о звонке"})
        old = (w.cw, w.hintsmod.OPERATOR_CONVS, w.HINT_THROTTLE, w.hintsmod.MODE)
        w.cw, w.hintsmod.OPERATOR_CONVS, w.HINT_THROTTLE = cw, [500], w.hintsmod.Throttle()
        w.x("INSERT OR IGNORE INTO testers (contact_id, at) VALUES (92, 0)")
        try:
            h = w.send_hint("handoff", 92, 77, "Гульнар", call=call)
            self.assertIn("25 000", h["say"], "a sum from the computed next step passes the check")
            self.assertEqual([p for p, _ in posted], ["/conversations/77/messages", "/conversations/500/messages"])
            self.assertTrue(posted[0][1]["private"] and posted[0][1]["content"].startswith("💡"))
            self.assertNotIn("private", posted[1][1], "the operator's own chat gets a real message")
            self.assertTrue(posted[1][1]["content"].startswith("Продавец передал диалог менеджеру: Гульнар"))
            self.assertIsNone(w.send_hint("handoff", 92, 77, call=call), "one hint per chat and trigger in 10 min")
            self.assertIsNone(w.send_hint("handoff", 93, 78, call=call), "not a tester: no unasked hints")
            self.assertIsNotNone(w.send_hint("ask", 93, 78, call=call, to_operator=False), "asked: always")
            w.hintsmod.MODE = "off"
            self.assertIsNone(w.send_hint("ask", 93, 79, call=call))
        finally:
            w.cw, w.hintsmod.OPERATOR_CONVS, w.HINT_THROTTLE, w.hintsmod.MODE = old
            w.x("DELETE FROM testers WHERE contact_id=92")

    def test_rating_report(self):
        w.x("INSERT OR REPLACE INTO portraits (contact_id, data, score, tier, why, seen_msg, updated_at, prior) "
            "VALUES (94, '{}', 80, 'HOT', '[]', 0, 0, 65)")
        w.x("INSERT OR REPLACE INTO portraits (contact_id, data, score, tier, why, seen_msg, updated_at, prior) "
            "VALUES (95, '{}', 40, 'WARM', '[]', 0, 0, 10)")
        w.x("INSERT INTO needs (message_id, conv_id, inbox_id, contact_id, service, confidence, message_at, found_at, "
            "status, offer_conv_id, sent_at) VALUES (9400, 50, 2, 94, 'online_voting', 0.9, 0, 0, 'sent', 940, 1)")
        w.x("INSERT OR IGNORE INTO handoffs (conv_id, contact_id, at) VALUES (940, 94, 0)")
        w.x("INSERT INTO optout_tiers (tier, prior, at) VALUES ('WARM', 'COLD', 0)")
        old = w.offer_outcome
        w.offer_outcome = lambda n, at: {"replied": True, "lead": False}
        try:
            rows, verdict = w.rating_report()
        finally:
            w.offer_outcome = old
            w.x("DELETE FROM portraits WHERE contact_id IN (94, 95)")
            w.x("DELETE FROM needs WHERE message_id=9400")
            w.x("DELETE FROM handoffs WHERE conv_id=940")
            w.x("DELETE FROM optout_tiers")
        self.assertEqual(rows["HOT"], {"people": 1, "offered": 1, "replied": 1, "qualified": 0, "manager": 1,
                                       "optout": 0})
        self.assertEqual(rows["COLD"]["people"], 2, "grouped by the prior score; an opt-out counted anonymously")
        self.assertEqual(rows["COLD"]["optout"], 1)
        self.assertIn("мало данных", verdict)


class Intake(unittest.TestCase):
    def payload(self, **k):
        p = {"event": "message_created", "id": 100, "content": "Лифт не работает третий день", "message_type": "incoming",
             "private": False, "created_at": "2026-11-24T10:00:00Z", "sender": {"id": 7, "name": "A", "type": "contact"},
             "conversation": {"id": 3, "inbox_id": 2, "group_type": "group", "labels": [w.WATCH_LABEL],
                              "meta": {"sender": {"name": "ЖК Тест"}}}}
        for key, v in k.items():
            if key in ("labels", "group_type"):
                p["conversation"][key] = v
            else:
                p[key] = v
        return p

    def test_stores_only_allowed_groups(self):
        self.assertEqual(w.intake(self.payload()), "stored")
        self.assertEqual(w.q("SELECT conv_id, contact_id, group_name FROM messages WHERE id=100")[0]["group_name"],
                         "ЖК Тест")
        self.assertEqual(w.intake(self.payload(id=101, labels=[])), "ignored:group_not_allowed")
        self.assertEqual(w.intake(self.payload(id=102, group_type="individual")), "ignored:individual")
        self.assertEqual(w.intake(self.payload(id=103, message_type="outgoing")), "ignored:not_incoming")
        self.assertEqual(w.intake({"event": "conversation_created"}), "ignored:event")

    def test_auto_testers(self):
        calls = []
        old = (w.AUTO_TESTERS, w.cw, w._spawn)
        w.AUTO_TESTERS, w._spawn = True, lambda fn, *a: fn(*a)
        w.cw = lambda method, path, body=None: (calls.append((method, path, body)), (200, {}))[1]
        try:
            w.intake(self.payload(id=110, sender={"id": 8, "name": "B", "type": "contact"}))
            w.intake(self.payload(id=111, sender={"id": 8, "name": "B", "type": "contact"}))
            w.intake(self.payload(id=112, sender={"id": 9, "name": "C", "type": "contact",
                                                  "custom_attributes": {w.TESTER_ATTR: True}}))
        finally:
            w.AUTO_TESTERS, w.cw, w._spawn = old
        self.assertEqual(calls, [("PATCH", "/contacts/8", {"custom_attributes": {w.TESTER_ATTR: True}})])
        self.assertTrue(w.policy_inputs(8, datetime.now(timezone.utc))["tester"])
        old = (w.cw, w._spawn)
        w.cw, w._spawn = (lambda method, path, body=None: (200, {})), (lambda fn, *a: None)
        try:  # AUTO_TESTERS off, the attribute cleared: a resident again from the next message
            w.intake(self.payload(id=113, sender={"id": 8, "name": "B", "type": "contact", "custom_attributes": {}}))
        finally:
            w.cw, w._spawn = old
        self.assertFalse(w.policy_inputs(8, datetime.now(timezone.utc))["tester"])


    def test_card_events(self):
        """The hooks for the orchestrator: a reply to our offer (once), the seller's handoff note, an opt-out."""
        got = []

        class Fake:
            def emit(self, type, contact_id, data=None, **kw):
                got.append((type, contact_id, (data or {}).get("service"), kw.get("once")))

        old = (w.EVENTS, w._spawn, w.cw, w.handback)
        handed = []
        w.EVENTS, w._spawn, w.handback = Fake(), (lambda fn, *a: None), handed.append
        w.cw = lambda method, path, body=None: (200, {})
        try:
            w.x("INSERT INTO needs (message_id, conv_id, inbox_id, contact_id, service, confidence, message_at, "
                "found_at, status, offer_conv_id) VALUES (900, 50, 2, 7, 'online_voting', 0.9, 0, 0, 'sent', 77)")
            dm = dict(group_type="individual")
            p = self.payload(id=120, **dm)
            p["conversation"]["id"] = 77
            self.assertEqual(w.intake(p), "ignored:individual:replied")
            p = self.payload(id=121, **dm)
            p["conversation"]["id"] = 78  # no offer of ours there
            self.assertEqual(w.intake(p), "ignored:individual")
            p = self.payload(id=123, private=True, message_type="outgoing", content="Заметка другого бота",
                             sender={"id": 3, "type": "agent_bot", "name": "Другой бот"}, **dm)
            p["conversation"]["id"] = 77
            self.assertNotEqual(w.intake(p), "lead", "another bot's note is not a sale handoff")
            p = self.payload(id=122, private=True, message_type="outgoing", content="Председатель, Астана, 100 кв.",
                             sender={"id": 1, "type": "agent_bot", "name": w.SELLER_BOT}, **dm)
            p["conversation"]["id"] = 77
            p["conversation"]["meta"] = {"sender": {"id": 7, "name": "A"}}
            self.assertEqual(w.intake(p), "lead")
            w.opt_out(7, 77, True)
            w.opt_out(7, 77, True)  # «стоп» again after writing on their own
            self.assertEqual(handed, [77, 77], "after «стоп» in a DM the seller gets the chat back, to answer later")
        finally:
            w.EVENTS, w._spawn, w.cw, w.handback = old
            w.x("DELETE FROM optout WHERE contact_id=7")
            w.x("DELETE FROM needs WHERE message_id=900")
        self.assertEqual(got, [("dm.replied", 7, "online_voting", "reply:77"),
                               ("lead.handoff", 7, "online_voting", "handoff:122"),
                               ("optout", 7, None, "optout:7"), ("optout", 7, None, None)],
                         "the first opt-out has the backfill's key, a later one is its own event")

    def test_hint_note_and_operator_chat(self):
        spawned = []
        old = (w._spawn, w.hintsmod.OPERATOR_CONVS)
        w._spawn, w.hintsmod.OPERATOR_CONVS = (lambda fn, *a: spawned.append((fn.__name__, a))), [500]
        try:
            p = self.payload(id=140, group_type="individual", private=True, message_type="outgoing", content="/hint",
                             sender={"id": 4, "type": "user"})
            p["conversation"].update(id=77, meta={"sender": {"id": 7, "name": "A"}})
            self.assertEqual(w.intake(p), "hint")
            p = self.payload(id=141, group_type="individual", content="Пришлите подсказки")
            p["conversation"]["id"] = 500
            self.assertEqual(w.intake(p), "ignored:operator_chat")
        finally:
            w._spawn, w.hintsmod.OPERATOR_CONVS = old
        self.assertEqual(spawned, [("send_hint", ("ask", 7, 77, "A", "", False, True))])

    def test_rate_note(self):
        """An operator's /rate note goes to the analyst as review.rated; other notes and a bot's /rate do not."""
        got = []

        class Fake:
            def emit(self, type, contact_id, data=None, **kw):
                got.append((type, contact_id, data, kw.get("once")))

        old = w.EVENTS
        w.EVENTS = Fake()
        try:
            dm = dict(group_type="individual", private=True, message_type="outgoing")
            p = self.payload(id=130, content="/rate 2 обещал сроки", sender={"id": 4, "type": "user", "name": "Оля"},
                             **dm)
            p["conversation"].update(id=77, meta={"sender": {"id": 7, "name": "A"}})
            self.assertEqual(w.intake(p), "rate")
            p = self.payload(id=131, content="просто заметка", sender={"id": 4, "type": "user"}, **dm)
            self.assertEqual(w.intake(p), "ignored:note")
            p = self.payload(id=132, content="/rate 5", sender={"id": 1, "type": "agent_bot", "name": "x"}, **dm)
            self.assertNotEqual(w.intake(p), "rate", "only a person rates")
        finally:
            w.EVENTS = old
        self.assertEqual(got, [("review.rated", 7, {"cw_conversation_id": 77, "text": "/rate 2 обещал сроки",
                                                    "message_id": 130, "rater_id": 4, "rater": "Оля"}, "rate:130")])

    def test_call_command(self):
        """/call: only a tester, not after «стоп», a known campaign, in hours, with a free line; then the endpoint."""
        calls, notes = [], []
        tester = {"id": 7, "phone_number": "+77000000000", "custom_attributes": {w.TESTER_ATTR: True}}
        state = {"contact": tester, "voice": {"active": 0, "max_calls": 2, "today": 0, "daily": 40}}

        def cw(method, path, body=None):
            calls.append((method, path, body))
            return (200, {"payload": state["contact"]}) if method == "GET" else (201, {"call_id": "x"})

        old = (w.cw, w.note, w._http, w.campaigns, w.quiet_for)
        w.cw, w.note = cw, (lambda conv, text: notes.append(text))
        w._http = lambda method, url, body=None, headers=None, timeout=30: (200, state["voice"])
        w.campaigns = lambda: {"votes": {"title": "сбор голосов"}}
        w.quiet_for = lambda now, tester: False
        dm = lambda text, **c: {"id": 500, "content": text, "conversation": {"id": 77, "group_type": "individual",
                                                                            "meta": {"sender": {"id": 7}}, **c}}
        try:
            self.assertEqual(w.call_command(dm("/call votes")), "placed")
            self.assertEqual(calls[-1], ("POST", "/conversations/77/voice_agent_call",
                                         {"campaign": "votes", "name": "", "key": "note-500"}))
            self.assertEqual(w.call_command(dm("/call")), "refused")
            self.assertIn("/call votes", notes[-1], "without a campaign the note lists them")
            self.assertEqual(w.call_command(dm("/call votes", group_type="group")), "refused:group")
            state["contact"] = {**tester, "custom_attributes": {}}
            self.assertEqual(w.call_command(dm("/call votes")), "refused")
            self.assertIn("тестировщикам", notes[-1])
            state["contact"] = {**tester, "custom_attributes": {w.TESTER_ATTR: True, w.OPTOUT_ATTR: True}}
            self.assertEqual(w.call_command(dm("/call votes")), "refused")
            self.assertIn("стоп", notes[-1])
            state["contact"], state["voice"] = tester, {"active": 2, "max_calls": 2, "today": 0, "daily": 40}
            self.assertEqual(w.call_command(dm("/call votes")), "refused")
            self.assertIn("заняты", notes[-1])
            w.quiet_for = lambda now, tester: True
            state["voice"] = {"active": 0, "max_calls": 2, "today": 0, "daily": 40}
            self.assertEqual(w.call_command(dm("/call votes")), "refused")
            self.assertIn("не звоним", notes[-1])
        finally:
            w.cw, w.note, w._http, w.campaigns, w.quiet_for = old
        self.assertEqual(sum(1 for c in calls if c[0] == "POST"), 1, "only the first one rang")

    def test_button_commands(self):
        """The operator's macros: /role keeps a role the person's words do not replace, /tester ticks the
        attribute, /calls sets or clears the call policy Chatwoot reads; none of them works in a group."""
        calls, notes, events = [], [], []

        class Fake:
            def emit(self, type, contact_id, data=None, **kw):
                events.append((type, contact_id, data))

        old = (w.cw, w.note, w.EVENTS, w.CALL_AGENT_INBOXES)
        w.cw = lambda method, path, body=None: calls.append((method, path, body)) or (200, {})
        w.note, w.EVENTS, w.CALL_AGENT_INBOXES = (lambda conv, text: notes.append(text)), Fake(), {"2"}
        dm = lambda text, **c: {"id": 600, "content": text, "sender": {"id": 4, "type": "user", "name": "Оля"},
                                "conversation": {"id": 78, "inbox_id": 2, "group_type": "individual",
                                                 "meta": {"sender": {"id": 8, "name": "B"}}, **c}}
        try:
            w.x("DELETE FROM profiles WHERE contact_id=8")
            self.assertEqual(w.button_command(dm("/role chairman")), "role")
            self.assertEqual(w.load_profile(8)["role"], {"value": "CHAIRMAN", "quote": "", "message_id": None,
                                                         "source": "operator", "by": "Оля"})
            self.assertIn(("PATCH", "/contacts/8", {"custom_attributes": {w.PROFILE_ATTR: "Роль: председатель ОСИ"}}),
                          calls)
            self.assertEqual(events[0][0], "profile.updated")
            self.assertEqual((events[0][2]["role"], events[0][2]["quotes"]), ("CHAIRMAN", {}))
            self.assertIn("оператор", events[0][2]["note"])
            self.assertIn("председатель ОСИ", notes[-1])
            self.assertEqual(w.button_command(dm("/role king")), "refused")
            self.assertIn("/role chairman", notes[-1])
            self.assertEqual(w.button_command(dm("/role chairman", group_type="group")), "refused:group")

            self.assertEqual(w.button_command(dm("/tester on")), "tester")
            self.assertEqual(calls[-1], ("PATCH", "/contacts/8", {"custom_attributes": {w.TESTER_ATTR: True}}))
            self.assertTrue(w.q("SELECT 1 FROM testers WHERE contact_id=8"))
            self.assertEqual(w.button_command(dm("/tester off")), "tester")
            self.assertFalse(w.q("SELECT 1 FROM testers WHERE contact_id=8"))

            self.assertEqual(w.button_command(dm("/calls operator")), "calls")
            self.assertEqual(calls[-1], ("PATCH", "/contacts/8", {"custom_attributes": {w.CALL_POLICY_ATTR: "Оператор"}}))
            self.assertIn("агент не берёт", notes[-1])
            self.assertEqual(w.button_command(dm("/calls default")), "calls")
            self.assertEqual(calls[-1], ("POST", "/contacts/8/destroy_custom_attributes",
                                         {"custom_attributes": [w.CALL_POLICY_ATTR]}))
            self.assertIn("как у номера: отвечает голосовой агент", notes[-1], "inbox 2 is an agent inbox")
            self.assertEqual(w.button_command(dm("/calls default", inbox_id=5)), "calls")
            self.assertIn("как у номера: звонят у оператора", notes[-1], "any other inbox: the operator's phone")
            self.assertEqual(w.button_command(dm("/calls maybe")), "refused")

            p = self.payload(id=601, content="/calls reject", private=True, message_type="outgoing",
                             sender={"id": 4, "type": "user", "name": "Оля"}, group_type="individual")
            spawned = []
            old_spawn, w._spawn = w._spawn, lambda fn, *a: spawned.append(fn.__name__)
            try:
                self.assertEqual(w.intake(p), "button")
            finally:
                w._spawn = old_spawn
            self.assertEqual(spawned, ["button_command"])
        finally:
            w.cw, w.note, w.EVENTS, w.CALL_AGENT_INBOXES = old

    def test_callbacks_tick(self):
        """A callback at the named time rings once through the same checks; busy lines wait for the next minute."""
        calls, notes = [], []
        tester = {"id": 7, "phone_number": "+77000000000", "custom_attributes": {w.TESTER_ATTR: True}}
        state = {"voice": {"active": 2, "max_calls": 2, "today": 0, "daily": 40}}
        due = {"due": [{"outcome_id": 9, "call_id": 3, "peer": "77000000000", "campaign": "lead",
                        "callback": "завтра в три", "callback_at": 1.0, "conversation_id": 77}]}

        def cw(method, path, body=None):
            calls.append((method, path, body))
            if path == "/conversations/77":
                return 200, {"meta": {"sender": {"id": 7}}}
            return (200, {"payload": tester}) if method == "GET" else (201, {"call_id": "x"})

        def http(method, url, body=None, headers=None, timeout=30):
            return (200, due) if url.endswith("/callbacks") else (200, state["voice"])

        old = (w.cw, w.note, w._http, w.campaigns, w.quiet_for)
        w.cw, w.note, w._http = cw, (lambda conv, text: notes.append((conv, text))), http
        w.campaigns = lambda: {"lead": {"title": "перезвон по заявке"}}
        w.quiet_for = lambda now, tester: False
        w.x("DELETE FROM callbacks_done")
        try:
            w.callbacks_tick()
            self.assertEqual((calls[-1][0], notes), ("GET", []), "lines busy: nothing yet, no note")
            state["voice"] = {"active": 0, "max_calls": 2, "today": 0, "daily": 40}
            w.callbacks_tick()
            w.callbacks_tick()
        finally:
            w.cw, w.note, w._http, w.campaigns, w.quiet_for = old
        posts = [c for c in calls if c[0] == "POST"]
        self.assertEqual(posts, [("POST", "/conversations/77/voice_agent_call",
                                  {"campaign": "lead", "name": "", "key": "cb-9"})], "once")
        self.assertEqual(len(notes), 1)
        self.assertIn("Перезваниваю, просил перезвонить: «завтра в три»", notes[0][1])

class Dialog(unittest.TestCase):
    """Level 1 of the dialog core in the seller's private chats: what the person said about themselves."""

    def test_kb_prefetch(self):
        """The search query and the passages the seller reads from salesbot_kb."""
        turns = [{"id": 1, "who": "assistant", "text": "Сколько квартир в вашем доме?"},
                 {"id": 2, "who": "person", "text": "80"}]
        self.assertEqual(w.kb_query(turns, turns[1:]), "сколько квартир в вашем доме? 80", "a short answer + question")
        long = [{"id": 3, "who": "person", "text": "Здравствуйте, сколько стоит онлайн-голосование для ОСИ?"}]
        self.assertEqual(w.kb_query(turns + long, long), long[0]["text"])
        hits = [{"documentTitle": "Голосование", "content": "Lite 12 000\n тенге"},
                {"documentTitle": "Голосование", "content": "Lite 12 000 тенге"},
                {"documentTitle": "Каталог", "content": "x" * 3000}]
        v = w.kb_passages(hits, "цена?")
        self.assertEqual(v[0], "По реплике «цена?»: [1] Голосование: Lite 12 000 тенге", "one line, no duplicate")
        self.assertTrue(v[1].startswith("(продолжение) [2] Каталог: xxx"), "the next passage in the second value")
        self.assertTrue(all(len(x) <= 1450 for x in v), "Chatwoot keeps 1500 characters per value")
        self.assertEqual(len(w.kb_passages(hits * 3, "q")), 2)
        self.assertEqual(w.kb_passages([], "цена?"), ["По реплике «цена?»: в базе знаний ничего не найдено", ""])

    def test_extract_keep_show_forget(self):
        msgs = [{"id": 1, "message_type": 1, "content": "Вы председатель ОСИ?"},
                {"id": 2, "message_type": 0, "content": "Да, дом на Абая 10, 120 квартир"}]
        calls, got, prompts = [], [], []

        class Fake:
            def emit(self, type, contact_id, data=None, **kw):
                got.append((type, contact_id, data, kw.get("once")))

        def cw(method, path, body=None):
            calls.append((method, path, body))
            return (200, {"payload": list(msgs)}) if method == "GET" else (200, {})

        def model(system, user, schema):
            prompts.append(user)
            return json.dumps({"role": "CHAIRMAN", "role_quote": "Да", "house": "Абая 10",
                               "house_quote": "дом на Абая 10", "apartments": 120, "apartments_quote": "120 квартир"},
                              ensure_ascii=False)

        old = (w.EVENTS, w.cw, w._spawn, w.DIALOG_EXTRACT)
        w.EVENTS, w.cw, w._spawn, w.DIALOG_EXTRACT = Fake(), cw, (lambda fn, *a: None), "testers"
        tester = {"id": 31, "name": "Т", "type": "contact", "custom_attributes": {w.TESTER_ATTR: True}}
        dm = {"event": "message_created", "id": 2, "content": msgs[1]["content"], "message_type": "incoming",
              "private": False, "sender": tester, "conversation": {"id": 90, "inbox_id": 2, "group_type": "individual"}}
        try:
            self.assertEqual(w.intake(dm), "ignored:individual")
            self.assertEqual(w.due_dialogs(), [], "waits for the person's pause")
            [(conv, info)] = w.due_dialogs(time.time() + w.DIALOG_DEBOUNCE + 1)
            self.assertEqual((conv, info["contact_id"]), (90, 31))
            self.assertEqual(w.process_dialog(conv, info, call=model), ["role", "house", "apartments"])
            self.assertEqual(calls[-2], ("PATCH", "/contacts/31", {"custom_attributes": {
                w.PROFILE_ATTR: "Роль: председатель ОСИ; дом: Абая 10; квартир: 120"}}))
            method, path, body = calls[-1]
            self.assertEqual((method, path, sorted(body["custom_attributes"]), body["merge"]),
                             ("POST", "/conversations/90/custom_attributes", sorted([w.PROFILE_STAMP_ATTR, w.NEXT_ATTR]), True),
                             "the stamp makes Chatwoot send the fresh contact to the seller (conversation_updated)")
            self.assertTrue(body["custom_attributes"][w.NEXT_ATTR].startswith("HANDOFF:"),
                            "level 3: a chairman with a house goes to the manager")
            [(typ, cid, data, once), qualified] = got
            self.assertEqual((typ, cid, data["role"], data["apartments"], once), ("profile.updated", 31, "CHAIRMAN", 120,
                                                                                 "profile:90:2"))
            self.assertEqual((qualified[0], qualified[2]["stage"], qualified[3]),
                             ("lead.qualified", "QUALIFIED", "lead.qualified:31:90"), "a chairman with a house: level 2")
            self.assertEqual(w.process_dialog(conv, info, call=model), [], "nothing new since the last read")
            msgs.append({"id": 3, "message_type": 0, "content": "Спасибо"})
            self.assertEqual(w.process_dialog(conv, info, call=model), [])
            self.assertEqual(len(prompts), 1, "no role, house or number in «Спасибо»: no model call")
            msgs.append({"id": 4, "message_type": 0, "content": "Ой, квартир 228"})
            model2 = lambda s, u, sch: json.dumps({"role": "", "role_quote": "", "house": "", "house_quote": "",
                                                   "apartments": 228, "apartments_quote": "квартир 228"})
            self.assertEqual(w.process_dialog(conv, info, call=model2), ["apartments"])
            self.assertEqual([g[0] for g in got[2:]], ["profile.updated"], "a correction does not qualify again")
            self.assertEqual(w.load_profile(31)["apartments"]["value"], 228)
            self.assertEqual(w.load_profile(31)["role"]["value"], "CHAIRMAN", "other fields kept")
            # not a tester, opted out, or switched off: nothing scheduled
            for sender, mode in (({**tester, "custom_attributes": {}}, "testers"),
                                 ({**tester, "custom_attributes": {w.TESTER_ATTR: True, w.OPTOUT_ATTR: True}}, "all"),
                                 (tester, "off")):
                w.DIALOG_EXTRACT = mode
                w.intake(dict(dm, sender=sender))
                self.assertEqual(w.due_dialogs(time.time() + 3600), [], mode)
            w.opt_out(31, 90, False)
            self.assertEqual(w.load_profile(31), {}, "«стоп» deletes what they said")
            self.assertIn(("POST", "/contacts/31/destroy_custom_attributes", {"custom_attributes": [w.PROFILE_ATTR, w.PORTRAIT_ATTR]}),
                          calls)
            self.assertEqual(w.process_dialog(conv, info, call=model), [], "nothing read after «стоп»")
        finally:
            w.EVENTS, w.cw, w._spawn, w.DIALOG_EXTRACT = old
            w.x("DELETE FROM optout WHERE contact_id=31")


class VoiceNote(unittest.TestCase):
    """A voice note in a private chat: level 1 waits for agents' transcription, then reads it like text."""

    def test_wait_then_read(self):
        audio = {"file_type": "audio", "meta": {}}
        msgs = [{"id": 1, "message_type": 1, "content": "Вы председатель ОСИ?"},
                {"id": 2, "message_type": 0, "content": "", "attachments": [audio]}]
        calls = []

        def cw(method, path, body=None):
            calls.append((method, path))
            return (200, {"payload": [dict(m) for m in msgs]}) if method == "GET" else (200, {})

        model = lambda s, u, sch: json.dumps({"role": "CHAIRMAN", "role_quote": "председатель", "house": "",
                                              "house_quote": "", "apartments": 120, "apartments_quote": "120 квартир"},
                                             ensure_ascii=False)
        old = (w.EVENTS, w.cw, w._spawn, w.handback)
        w.EVENTS, w.cw = type("E", (), {"emit": lambda *a, **k: None})(), cw
        w._spawn, w.handback = (lambda fn, *a: fn(*a)), (lambda conv_id: None)
        info = {"contact_id": 41, "inbox_id": 4}
        try:
            self.assertEqual(w.process_dialog(91, info, call=model), [], "not transcribed yet")
            [(conv, again)] = [d for d in w.due_dialogs(time.time() + w.AUDIO_RETRY + 1) if d[0] == 91]
            self.assertEqual((conv, again["audio_tries"]), (91, 1))
            audio["meta"] = {"transcribed_text": "Да, я председатель, у нас 120 квартир"}
            self.assertEqual(w.process_dialog(conv, again, call=model), ["role", "apartments"])
            msgs.append({"id": 3, "message_type": 0, "content": "", "attachments": [
                {"file_type": "audio", "meta": {"transcribed_text": "Стоп"}}]})
            self.assertEqual(w.process_dialog(conv, again, call=model), [])
            self.assertTrue(w.opted_out(41), "«стоп» in a voice note")
        finally:
            w.EVENTS, w.cw, w._spawn, w.handback = old
            w.x("DELETE FROM optout WHERE contact_id=41")
            w.forget_profile(41)


class Rescue(unittest.TestCase):
    """A private chat the seller handed to a manager, and nobody answers the person: it goes back to the seller."""

    def msgs(self, *rows):
        out = []
        for i, (kind, who) in enumerate(rows, 1):
            sender = {"seller": {"type": "agent_bot", "name": w.SELLER_BOT}, "manager": {"type": "user", "name": "М"},
                      "person": {"type": "contact"}}[who]
            out.append({"id": i, "message_type": {"in": 0, "out": 1, "note": 1, "activity": 2}[kind],
                        "private": kind == "note", "sender": sender})
        return out

    def test_waiting_after_handoff(self):
        f = w.waiting_after_handoff
        self.assertTrue(f(self.msgs(("in", "person"), ("out", "seller"), ("note", "seller"), ("activity", "seller"),
                                    ("in", "person"))), "notes and activity rows are not answers")
        self.assertFalse(f(self.msgs(("in", "person"), ("out", "seller"))), "nothing new from the person")
        self.assertFalse(f(self.msgs(("out", "seller"), ("out", "manager"), ("in", "person"))), "a manager talks")
        self.assertFalse(f(self.msgs(("out", "manager"), ("in", "person"))))
        self.assertFalse(f(self.msgs(("in", "person"))), "the seller never answered: not a handoff")

    def test_schedule_and_rescue(self):
        calls, msgs = [], self.msgs(("in", "person"), ("out", "seller"), ("in", "person"))
        state = {"status": "open"}

        def cw(method, path, body=None):
            calls.append((method, path))
            if path == "/conversations/77":
                return 200, dict(state)
            return 200, {"payload": msgs}

        def agents(method, path):
            calls.append(("agents", method, path))
            if method == "GET":
                return 200, {"conversations": [{"id": "5", "chatwootConversationId": 7},
                                               {"id": "9", "chatwootConversationId": 77}]}
            return 200, {"outcome": "posted"}

        old = (w.cw, w.agents, w.AGENTS_KEY, w._spawn)
        w.cw, w.agents, w.AGENTS_KEY, w._spawn = cw, agents, "k", (lambda fn, *a: None)
        person = {"id": 31, "type": "contact", "custom_attributes": {w.TESTER_ATTR: True}}
        dm = {"event": "message_created", "id": 3, "content": "Сколько стоит?", "message_type": "incoming",
              "private": False, "sender": person,
              "conversation": {"id": 77, "inbox_id": 2, "group_type": "individual", "status": "open"}}
        try:
            w.intake(dm)
            w.intake(dict(dm, id=4))
            self.assertEqual(w.due_rescues(), [], "waits for a manager first")
            [(conv, info)] = w.due_rescues(time.time() + w.TESTER_HANDOFF_WAIT + 1)
            self.assertEqual((conv, info["tester"]), (77, True), "one check for two messages")
            self.assertEqual(w.rescue(conv, info), "reengaged")
            self.assertEqual([c for c in calls if c[0] == "agents"],
                             [("agents", "GET", "/v1/conversations?q=77&limit=20"),
                              ("agents", "POST", "/v1/conversations/9/return"),
                              ("agents", "POST", "/v1/conversations/9/reengage")])
            state["status"] = "pending"
            self.assertEqual(w.rescue(conv, info), "not_open", "the operator handed it back meanwhile")
            w.intake(dict(dm, conversation={**dm["conversation"], "status": "pending"}))
            self.assertEqual(w.due_rescues(time.time() + w.HANDOFF_WAIT + 1), [], "the seller holds it: nothing to do")
        finally:
            w.cw, w.agents, w.AGENTS_KEY, w._spawn = old


class ReplyCheck(unittest.TestCase):
    """Level 4: the seller's public replies in private chats are checked; a broken rule leaves the operator a note."""

    def test_reply_is_checked(self):
        notes, spawned = [], []
        old = (w.cw, w._spawn, w.note)
        w.KB_DIR, w.SUMS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "kb", "pages"), None
        w._spawn = lambda fn, *a: spawned.append((fn, a))
        w.note = lambda conv, text: notes.append((conv, text))
        w.cw = lambda m, path, body=None: (200, {"payload": [{"message_type": 0, "content": "Сколько стоит?"}]})
        seller = {"type": "agent_bot", "name": w.SELLER_BOT}
        reply = {"event": "message_created", "id": 501, "message_type": "outgoing", "private": False,
                 "content": "Диспетчерская стоит 15 000 тенге, менеджер свяжется в ближайшее время.", "sender": seller,
                 "conversation": {"id": 91, "group_type": "individual",
                                  "meta": {"sender": {"id": 41, "custom_attributes": {w.TESTER_ATTR: True}}}}}
        try:
            self.assertEqual(w.intake(reply), "reply")
            self.assertNotEqual(w.intake(dict(reply, private=True)), "reply", "a note is not a reply")
            self.assertEqual(w.intake(dict(reply, sender={"type": "user", "name": "М"})), "ignored:not_incoming")
            [(fn, args)] = [x for x in spawned if x[0].__name__ == "review_reply"]  # the note also spawns a hint
            issues = fn(*args)
            self.assertEqual(sorted(c for c, _ in issues), ["handoff", "price", "timeframe"], "role never given")
            self.assertIn("сумма не из каталога", notes[0][1])
            self.assertEqual(w.q("SELECT codes FROM reply_checks WHERE message_id=501")[0]["codes"], "price,timeframe,handoff")
            self.assertEqual(fn(91, 502, "Тариф Lite — 12 000 тенге.", args[3]), [], "a catalog price is fine")
        finally:
            w.cw, w._spawn, w.note = old


class Simulated(unittest.TestCase):
    def test_sim_contacts_make_no_cards(self):
        got = []

        class Fake:
            def emit(self, type, contact_id, data=None, **kw):
                got.append(contact_id)

        old = (w.EVENTS, w._spawn)
        w.EVENTS, w._spawn = Fake(), (lambda fn, *a: None)
        try:
            dm = {"event": "message_created", "id": 7001, "content": "стоп", "message_type": "incoming", "private": False,
                  "sender": {"id": 77, "type": "contact", "identifier": "sim:abc"},
                  "conversation": {"id": 700, "group_type": "individual"}}
            w.intake(dm)
            w.emit("optout", 77, {})
            w.emit("optout", 78, {})
            self.assertEqual(got, [78])
        finally:
            w.EVENTS, w._spawn = old


class Guardrail(unittest.TestCase):
    """agents asks POST /guardrail before delivery; a broken rule comes back as a replacement, never a block."""

    def setUp(self):
        w.KB_DIR, w.SUMS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "kb", "pages"), None

    def test_allow_and_replace(self):
        calls = []
        old = w.cw
        w.cw = lambda m, path, body=None: (calls.append(path), (200, {"meta": {"sender": {"id": 5}}, "payload": []}))[1]
        try:
            a = w.guardrail({"candidateId": "c1", "candidate": {"text": "Тариф Lite — 12 000 тенге."}})
            self.assertEqual(a, {"candidateId": "c1", "decision": "allow"})
            self.assertEqual(calls, [], "a clean reply costs no Chatwoot call")
            a = w.guardrail({"candidateId": "c2", "chatwootConversationId": 9,
                             "candidate": {"text": "Менеджер свяжется с вами в течение часа."}})
            self.assertEqual((a["decision"], a["text"]), ("replace", "Менеджер свяжется с вами."))
            a = w.guardrail({"candidateId": "c3", "chatwootConversationId": 9,
                             "toolCalls": [{"name": "search_knowledge", "result": "Тариф Макси 33 000 тенге"}],
                             "candidate": {"text": "Макси стоит 33 000 тенге."}})
            self.assertEqual(a["decision"], "allow", "a sum the knowledge search returned this turn")
            a = w.guardrail({"candidateId": "c4", "chatwootConversationId": 9,
                             "candidate": {"text": "Стоит 15 000 тенге."}})
            self.assertEqual(a["decision"], "replace")
            self.assertNotIn("15 000", a["text"])
            self.assertTrue(w.q("SELECT * FROM guard_fixes WHERE conv_id=9"))
        finally:
            w.cw = old


class Prune(unittest.TestCase):
    def test_old_processed_messages_go(self):
        now = time.time()
        rows = [(9001, "done", now - 40 * 86400), (9002, "new", now - 40 * 86400), (9003, "done", now - 86400)]
        for mid, state, at in rows:
            w.x("INSERT INTO messages (id, conv_id, inbox_id, group_name, contact_id, author, text, created_at, state) "
                "VALUES (?,1,1,'g',1,'a','t',?,?)", (mid, at, state))
        w.prune(now)
        left = {r["id"] for r in w.q("SELECT id FROM messages WHERE id IN (9001, 9002, 9003)")}
        self.assertEqual(left, {9002, 9003}, "an unprocessed batch is never lost")
        w.x("INSERT INTO guard_fixes (conv_id, at, codes) VALUES (1, ?, 'price')", (now - 40 * 86400,))
        w.x("INSERT INTO reply_checks (message_id, conv_id, at, codes) VALUES (9101, 1, ?, '')", (now - 40 * 86400,))
        w.prune(now)
        self.assertFalse(w.q("SELECT * FROM guard_fixes WHERE at < ?", (now - 30 * 86400,)))
        self.assertFalse(w.q("SELECT * FROM reply_checks WHERE message_id=9101"))


class HandbackRace(unittest.TestCase):
    """The person answers the offer before the hand-back: the agent ignored it (conversation open), so after the
    macro group-watcher asks the agent to answer what is waiting."""

    def run_with(self, msgs):
        calls = []

        def cw(method, path, body=None):
            calls.append((method, path))
            if path.endswith("/messages"):
                return 200, {"payload": msgs}
            return 200, {}

        def agents(method, path):
            calls.append(("agents", method, path))
            return (200, {"conversations": [{"id": "4", "chatwootConversationId": 12}]}) if method == "GET" \
                else (200, {"outcome": "posted"})

        old = (w.cw, w.agents, w.AGENTS_KEY)
        w.cw, w.agents, w.AGENTS_KEY = cw, agents, "k"
        try:
            return w.answer_if_waiting(12, pause=0), calls
        finally:
            w.cw, w.agents, w.AGENTS_KEY = old

    def test_reengage_only_when_waiting(self):
        offer = {"id": 1, "message_type": 1, "sender": {"type": "user"}}
        note = {"id": 3, "message_type": 1, "private": True}
        st, calls = self.run_with([offer, {"id": 2, "message_type": 0}, note])
        self.assertEqual((st, calls[-1]), (200, ("agents", "POST", "/v1/conversations/4/reengage")))
        st, calls = self.run_with([offer, note])
        self.assertIsNone(st, "nobody wrote yet: the macro covers the next message")
        self.assertFalse([c for c in calls if c[0] == "agents"])


class GroupAnswers(unittest.TestCase):
    def setUp(self):
        w.x("DELETE FROM faq"); w.x("DELETE FROM group_answers"); w.x("DELETE FROM messages")
        self.calls, self.posts = [], []
        vecs = {"Сколько стоит онлайн-голосование?": [1, 0, 0], "А голосование онлайн почём?": [0.95, 0.3, 0],
                "Сколько стоит голосование в e-KNOT?": [0.97, 0.2, 0], "Где взять приложение e-KNOT?": [0, 1, 0],
                "На какой счёт скидываться на домофон?": [0, 0, 1], "Куда переводить деньги за домофон?": [0, 0.3, 0.95],
                "Кто знает, во сколько собрание?": [0.6, 0, 0.8]}

        def llm(path, body):
            self.calls.append(path)
            if path == "/embeddings":
                return 200, {"data": [{"embedding": vecs.get(body["input"][0], [0.3, 0.3, 0.3])}]}
            return 200, {"choices": [{"message": {"content": json.dumps(
                {"answerable": True, "stable": True, "lang": "ru", "answer": "Lite 12 000 тенге."})}}]}

        self.f = w.faqmod.Faq(q=w.q, x=w.x, llm=llm, cw=lambda m, p, b=None: (self.posts.append(b), (200, {}))[1],
                              catalog_path=w.CATALOG_PATH, catalog_roots=["голосов"], log=w.log)

    def row(self, i, text, conv=50, contact=None, author=None, store=False, ago=0):
        r = {"id": i, "conv_id": conv, "contact_id": contact or 100 + i, "author": author, "text": text,
             "created_at": time.time() - ago}
        if store:
            w.x("INSERT INTO messages (id, conv_id, inbox_id, contact_id, author, text, created_at) VALUES (?,?,?,?,?,?,?)",
                (r["id"], conv, 1, r["contact_id"], author, text, r["created_at"]))
        return r

    def test_thread_follow_up(self):
        """A reply to our answer continues the thread in the group; «спасибо» gets no answer; a cap per hour."""
        seen = []

        def llm(path, body):
            seen.append(body["messages"][1]["content"])
            last = body["messages"][1]["content"].rsplit("Жилец: ", 1)[-1]
            reply = not last.lower().startswith("спасибо")
            return 200, {"choices": [{"message": {"content": json.dumps(
                {"reply": reply, "lang": "ru", "answer": "Председатель подаёт заявку, дальше всё в приложении."})}}]}

        self.f.llm = llm
        chain = [("Жилец", "Хотим переизбрать председателя, как собрать собрание?"),
                 ("Помощник e-KNOT", "По закону нужно 10% собственников."), ("Жилец", "Как это работает?")]
        self.assertTrue(self.f.thread(self.row(119, "Как это работает?"), chain))
        self.assertEqual(self.posts[-1]["content_attributes"], {"in_reply_to": 119})
        self.assertIn("Помощник e-KNOT: По закону", seen[-1], "the model sees the whole thread")
        self.assertTrue(w.answered_in_group(119), "the need path skips a message answered in the thread")
        self.assertFalse(self.f.thread(self.row(121, "Спасибо!"), chain[:2] + [("Жилец", "Спасибо!")]))
        old = w.faqmod.THREAD_PER_HOUR
        w.faqmod.THREAD_PER_HOUR = 1
        try:
            self.assertFalse(self.f.thread(self.row(122, "А сколько стоит?"), chain), "the hourly cap")
        finally:
            w.faqmod.THREAD_PER_HOUR = old

    def test_reply_chain(self):
        me = w.my_user_id
        msgs = {"payload": [
            {"id": 116, "message_type": 0, "sender": {"type": "contact", "id": 7}, "content": "Как собрать собрание?"},
            {"id": 117, "message_type": 1, "sender": {"type": "user", "id": 2}, "content": "Нужно 10%.",
             "content_attributes": {"in_reply_to": 116}},
            {"id": 118, "message_type": 1, "private": True, "sender": {"type": "user", "id": 2}, "content": "💡 карточка"},
            {"id": 120, "message_type": 0, "sender": {"type": "contact", "id": 8}, "content": "У нас так же",
             "content_attributes": {"in_reply_to": 116}}]}
        old = w.cw
        w.cw, w.my_user_id = (lambda m, p, b=None: (200, msgs)), (lambda: 2)
        try:
            chain = w.reply_chain(50, 117)
            self.assertEqual([(m["id"], m["ours"]) for m in chain], [(116, False), (117, True)])
            self.assertFalse(w.reply_chain(50, 120)[-1]["ours"], "a reply to a neighbour is not our thread")
        finally:
            w.cw, w.my_user_id = old, me

    def test_candidates(self):
        c = lambda t: w.faqmod.is_candidate(t, ["голосов"])  # noqa: E731
        self.assertTrue(c("Сколько стоит онлайн-голосование?"))
        self.assertTrue(c("e-KNOT қосымшасы тегін бе"))
        self.assertFalse(c("Кто оставил машину у подъезда?"), "a question, not about e-KNOT")
        self.assertFalse(c("Голосование в субботу"), "about the topic, not a question")

    def test_cache_by_meaning(self):
        self.assertTrue(self.f.handle(self.row(1, "Сколько стоит онлайн-голосование?")))
        self.assertIn("/chat/completions", self.calls)
        self.calls.clear()
        self.assertTrue(self.f.handle(self.row(2, "А голосование онлайн почём?", conv=51)))
        self.assertEqual(self.calls, ["/embeddings"], "same meaning: from the cache, no model call")
        self.assertEqual(self.posts[-1]["content_attributes"], {"in_reply_to": 2})
        self.assertEqual(w.q("SELECT hits FROM faq")[0]["hits"], 1)

    def test_every_asker_answered(self):
        self.assertTrue(self.f.handle(self.row(1, "Сколько стоит онлайн-голосование?")))
        self.assertTrue(self.f.handle(self.row(2, "Сколько стоит голосование в e-KNOT?")),
                        "another person asking the same in a busy chat gets the answer too")
        self.assertEqual(self.posts[-1]["content_attributes"], {"in_reply_to": 2})
        self.assertFalse(self.f.handle(self.row(3, "А голосование онлайн почём?", contact=101)))
        self.assertEqual(w.q("SELECT source FROM group_answers WHERE message_id=3")[0]["source"],
                         "none:repeat_same_person")

    def test_learns_chat_answer(self):
        q1 = self.row(1, "На какой счёт скидываться на домофон?", store=True)
        self.assertFalse(self.f.handle(q1), "not about e-KNOT and nothing learned yet")
        ans = self.row(2, "Kaspi Gold 4400 4301 2222 1111, Айгуль Т.", author="Айгуль Т.", store=True)
        self.assertTrue(self.f.learn(ans, q1))
        self.posts.clear()
        self.assertTrue(self.f.handle(self.row(3, "Куда переводить деньги за домофон?", contact=300)))
        self.assertIn("Здесь уже отвечали (Айгуль)", self.posts[-1]["content"])
        self.assertIn("Kaspi Gold", self.posts[-1]["content"])
        self.assertFalse(self.f.handle(self.row(4, "Куда переводить деньги за домофон?", conv=51)),
                         "learned answers stay in their own group")
        self.assertFalse(self.f.handle(self.row(5, "Куда переводить деньги за домофон?", contact=102)),
                         "the author of the answer is not quoted their own words")

    def test_backfill_earlier_askers(self):
        q1 = self.row(1, "На какой счёт скидываться на домофон?", store=True, ago=600)
        self.f.handle(self.row(2, "Куда переводить деньги за домофон?", store=True, ago=300))
        self.f.handle(self.row(3, "Кто знает, во сколько собрание?", store=True, ago=200))
        self.posts.clear()
        self.f.learn(self.row(4, "Kaspi Gold 4400 4301 2222 1111", author="Айгуль", store=True), q1)
        self.assertEqual([p["content_attributes"]["in_reply_to"] for p in self.posts], [2],
                         "the other asker of the same question gets the answer; the different question does not")

    def test_not_learned(self):
        q1 = self.row(1, "На какой счёт скидываться на домофон?", store=True)
        self.assertFalse(self.f.learn(self.row(2, "+1", store=True), q1))
        self.assertFalse(self.f.learn(self.row(3, "Тоже", store=True), q1))
        self.assertFalse(self.f.learn(self.row(4, "не знаю", store=True), q1))
        self.assertFalse(self.f.learn(self.row(5, "Kaspi 4400", contact=101, store=True), q1), "the asker themself")
        self.assertFalse(self.f.learn(self.row(6, "А вы у кого спрашивали?", store=True), q1), "a question back")
        self.f.learn(self.row(7, "Kaspi 4400", author="Айгуль", store=True), q1)
        w.x("UPDATE faq SET author_contact_id=777 WHERE conv_id=50")
        self.f.forget_contact(777)
        self.assertEqual(w.q("SELECT COUNT(*) AS n FROM faq WHERE conv_id=50")[0]["n"], 0, "opt-out forgets it")

    def test_quoted_id(self):
        self.assertEqual(w.quoted_id({"content_attributes": {"in_reply_to": 42}}), 42)
        self.assertEqual(w.quoted_id({"content_attributes": json.dumps({"in_reply_to": "43"})}), 43)
        self.assertIsNone(w.quoted_id({"content_attributes": {}}))

    def test_stale_material_misses(self):
        self.f.handle(self.row(1, "Сколько стоит онлайн-голосование?"))
        w.x("UPDATE faq SET kb_version='old'")
        self.calls.clear()
        self.f.handle(self.row(2, "А голосование онлайн почём?", conv=51))
        self.assertIn("/chat/completions", self.calls, "a changed site retires the cached answer")


if __name__ == "__main__":
    unittest.main(verbosity=1)
