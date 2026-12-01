#!/usr/bin/env python3
"""python3 -I stack/tickets/test_server.py: the readings window of the mock dispatcher, without HTTP."""
import os, pathlib, sys, tempfile, unittest
from datetime import datetime, timezone

os.environ["TICKETS_DB"] = os.path.join(tempfile.mkdtemp(), "t.db")
os.environ.setdefault("READINGS_WINDOW", "20-25")
os.environ.setdefault("UK_UTC_OFFSET", "5")
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import server as s  # noqa: E402

UTC = timezone.utc
BODY = {"meter_type": "cold_water", "value": "123.456", "address": "ул. Абая 12", "apartment": "45"}


class Window(unittest.TestCase):
    def test_days(self):
        self.assertIsNone(s.window_state(datetime(2026, 11, 20, 0, 0, tzinfo=UTC)), "20th, first day")
        self.assertIsNone(s.window_state(datetime(2026, 11, 25, 18, 59, tzinfo=UTC)), "25th 23:59 local")
        late = s.window_state(datetime(2026, 11, 25, 19, 0, tzinfo=UTC))  # 26th 00:00 in Astana
        self.assertEqual((late["today"], late["next_window_text"]), ("2026-11-26", "20 декабря"))
        early = s.window_state(datetime(2026, 12, 1, 6, 0, tzinfo=UTC))
        self.assertEqual((early["next_window_from"], early["window"]), ("2026-12-20", "с 20 по 25 число каждого месяца"))
        dec = s.window_state(datetime(2026, 12, 28, tzinfo=UTC))
        self.assertEqual(dec["next_window_from"], "2027-01-20", "over the year end")

    def test_submit_outside_is_refused(self):
        s.init_db()
        old = s.now
        try:
            s.now = lambda: datetime(2026, 12, 3, 9, 0, tzinfo=UTC)
            st, out = s.submit_reading(dict(BODY))
            self.assertEqual((st, out["error"], out["accepted"]), (422, "outside_window", False))
            s.now = lambda: datetime(2026, 12, 21, 9, 0, tzinfo=UTC)
            st, out = s.submit_reading(dict(BODY))
            self.assertIn(st, (200, 201))
            self.assertNotIn("error", out)
        finally:
            s.now = old


if __name__ == "__main__":
    unittest.main(verbosity=1)
