#!/usr/bin/env python3
"""python3 -I stack/dialog/test_check.py: level 4 of the dialog core (check.py), on the real catalog."""
import json, pathlib, sys, unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import check  # noqa: E402

STACK = HERE.parent
SUMS = check.allowed_sums(
    (STACK / "group-watcher" / "services.json").read_text(encoding="utf-8"),
    *[p.read_text(encoding="utf-8") for p in sorted((STACK / "kb" / "pages").glob("*.md"))])


def codes(text, **k):
    return [c for c, _ in check.check(text, SUMS, **k)]


class Check(unittest.TestCase):
    def test_catalog_prices_pass(self):
        self.assertTrue({"12000", "25000", "18000", "40000"} <= SUMS, sorted(SUMS)[:20])
        for t in ["Тариф Lite — 12 000 тенге, Стандарт — 25 000 ₸ за каждые 150 квартир.",
                  "Подписка 18 000 тенге в месяц.", "Онлайн дауыс беру 12 000 теңге тұрады.",
                  "Созыв собрания бесплатный, 0 тенге."]:
            self.assertEqual(codes(t), [], t)

    def test_invented_price(self):
        self.assertEqual(codes("Диспетчерская стоит 15 000 тенге в месяц"), ["price"])
        self.assertEqual(codes("Это около 7 тыс. тенге"), ["price"])
        self.assertEqual(codes("Ваш долг 15 000 тенге — сервис поможет", person_text="соседи должны 15 000 тенге"), [],
                         "the person's own figure")

    def test_promises(self):
        self.assertEqual(codes("Менеджер свяжется с вами в ближайшее время."), ["timeframe"])
        self.assertEqual(codes("Перезвоним через 2 часа"), ["timeframe"])
        self.assertEqual(codes("Мы гарантируем кворум"), ["guarantee"])
        self.assertEqual(codes("Кворум мы не гарантируем, но обзваниваем собственников"), [])

    def test_style(self):
        self.assertEqual(codes("Я бот, но помогу"), ["bot"])
        self.assertEqual(codes("Я цифровой помощник e-KNOT"), [])
        self.assertEqual(codes("**Тариф Lite** подходит"), ["markdown"])

    def test_handoff_before_role(self):
        t = "Передаю диалог менеджеру, он свяжется с вами."
        self.assertEqual(codes(t, stage="ROLE_UNKNOWN"), ["handoff"])
        self.assertEqual(codes(t, stage="QUALIFIED"), [])
        self.assertEqual(codes(t, stage="ROLE_UNKNOWN", person_text="Позовите живого человека"), [],
                         "the person asked for a human")
        self.assertEqual(codes(t), [], "stage unknown to the checker: no verdict")

    def test_note(self):
        n = check.note(check.check("Стоит 15 000 тенге, перезвоним через час", SUMS))
        self.assertIn("сумма не из каталога", n)
        self.assertIn("обещан срок", n)


if __name__ == "__main__":
    unittest.main(verbosity=1)
