#!/usr/bin/env python3
"""python3 -I stack/voice/test_lead.py: the sales call's context and the callback time, without Pipecat."""
import pathlib, sys, unittest
from datetime import datetime

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import lead  # noqa: E402

NOW = datetime(2026, 12, 1, 10, 0, tzinfo=lead.ASTANA).timestamp()  # Tuesday 10:00 Astana


class Lead(unittest.TestCase):
    def test_now_line(self):
        self.assertEqual(lead.now_line(NOW), "Сейчас вторник, 2026-12-01 10:00 по Астане.")

    def test_callback_epoch(self):
        at = lead.callback_epoch("2026-12-02 15:00", NOW)
        self.assertEqual(at - NOW, 29 * 3600)
        self.assertEqual(lead.callback_epoch("2026-12-02T9:30", NOW) - NOW, 23.5 * 3600)
        for bad in ("завтра в три", "", None, "2026-12-01 10:02", "2026-11-30 15:00", "2027-01-01 10:00",
                    "2026-13-01 10:00"):
            self.assertIsNone(lead.callback_epoch(bad, NOW), bad)

    def test_due(self):
        row = lambda oid, at, later=0: (oid, 1, "770", "lead", "в три", at, 77, later)  # noqa: E731
        got = lead.due([row(1, NOW - 60), row(2, NOW + 60), row(3, NOW - 3 * 3600), row(4, NOW - 60, 1)], NOW)
        self.assertEqual([d["outcome_id"] for d in got], [1], "due now; not future, not stale, not called again")
        self.assertEqual(got[0]["conversation_id"], 77)

    def test_context(self):
        msgs = [{"message_type": 1, "content": "Здравствуйте! Онлайн-голосование для ОСИ"},
                {"message_type": 0, "content": "Сколько стоит?"},
                {"message_type": 1, "private": True, "content": "заметка"},
                {"message_type": 2, "content": "активность"}]
        turns = lead.chat_turns(msgs)
        self.assertEqual(turns, [("e-KNOT", "Здравствуйте! Онлайн-голосование для ОСИ"), ("Человек", "Сколько стоит?")])
        t = lead.context_text("Айгуль", "роль: председатель; квартир: 120", "Расчёт: Стандарт 25 000 тенге", None,
                              turns, NOW)
        self.assertTrue(t.startswith("(человек взял трубку)\nСейчас вторник"))
        for part in ("Айгуль", "квартир: 120", "Стандарт 25 000", "Человек: Сколько стоит?"):
            self.assertIn(part, t)
        self.assertNotIn("заметка", t)
        self.assertIn("Переписки с ним нет", lead.context_text(None, None, None, None, [], NOW))


if __name__ == "__main__":
    unittest.main(verbosity=1)
