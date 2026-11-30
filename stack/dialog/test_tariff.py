#!/usr/bin/env python3
"""python3 -I stack/dialog/test_tariff.py: the price for the house (tariff.py) and the handoff step that carries it."""
import pathlib, re, sys, unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import check, policy, tariff  # noqa: E402

PAGE = (HERE.parent / "kb" / "pages" / "online_voting.md").read_text(encoding="utf-8")


def profile(n, role="CHAIRMAN"):
    p = {"role": {"value": role, "quote": "я председатель"}}
    if n is not None:
        p["apartments"] = {"value": n, "quote": f"{n} квартир"}
    return p


class Tariff(unittest.TestCase):
    def test_constants_match_the_page(self):
        for n, cond in [(tariff.LITE, "До 70 квартир"), (tariff.STANDARD, "За каждые 150 квартир"),
                        (tariff.SUBSCRIPTION, "до 450 квартир")]:
            self.assertRegex(PAGE, re.escape(f"{n:,}".replace(",", " ")) + r"\n[^\n]*" + re.escape(cond))

    def test_voting(self):
        self.assertEqual(tariff.voting(60), ("Lite", 12_000))
        self.assertEqual(tariff.voting(70), ("Lite", 12_000))
        self.assertEqual(tariff.voting(71), ("Стандарт", 25_000))
        self.assertEqual(tariff.voting(150), ("Стандарт", 25_000))
        self.assertEqual(tariff.voting(151), ("Стандарт", 50_000))
        self.assertEqual(tariff.voting(450), ("Стандарт", 75_000))
        self.assertIsNone(tariff.voting(0))

    def test_facts(self):
        self.assertIn("Lite, 12 000 тенге", tariff.facts(profile(60)))
        f = tariff.facts(profile(300))
        self.assertIn("для этого дома 50 000 тенге", f)
        self.assertIn("подписка 18 000 тенге в месяц", f)
        self.assertNotIn("подписка", tariff.facts(profile(500)))
        self.assertEqual(tariff.facts(profile(None)), "")

    def test_every_named_sum_passes_check(self):
        for n in (10, 70, 120, 300, 451, 2900):
            f = tariff.facts(profile(n))
            self.assertEqual(check.check(f, tariff.sums()), [], f)

    def test_handoff_step_carries_the_price(self):
        code, text = policy.next_step(profile(120))
        self.assertEqual(code, "HANDOFF")
        self.assertIn("Расчёт: Онлайн-голосование для 120 квартир: тариф Стандарт, 25 000 тенге", text)
        code, text = policy.next_step({"role": {"value": "CHAIRMAN"}, "house": {"value": "Абая 10"}})
        self.assertEqual(code, "HANDOFF")
        self.assertNotIn("Расчёт", text)
        self.assertIn("тариф из базы знаний", text)


if __name__ == "__main__":
    unittest.main(verbosity=1)
