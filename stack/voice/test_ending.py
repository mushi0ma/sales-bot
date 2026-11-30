#!/usr/bin/env python3
"""python3 -I stack/voice/test_ending.py: how a call ends (ending.py), in Russian and Kazakh."""
import pathlib, sys, unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import ending  # noqa: E402


class Ending(unittest.TestCase):
    def test_requests_to_end(self):
        for t in ["Стоп.", "стоп стоп", "Хватит, спасибо", "Положите трубку", "Не звоните мне больше", "Отбой",
                  "Тоқта.", "Тоқтаңыз", "Жетеді, рақмет", "Болды", "Керек емес", "Тұтқаны қойыңыз",
                  "Маған қоңырау шалмаңыз", "Енді хабарласпаңыз"]:
            self.assertTrue(ending.wants_hangup(t), t)

    def test_not_requests(self):
        for t in ["Всё?", "Мне никто не звонил", "Стоп, а сколько стоит?", "Это всё, что нужно для голосования?",
                  "Болды ма?", "Үйде жүз жиырма пәтер бар", "Председатель не отвечает", "Не надо ли платить заранее?"]:
            self.assertFalse(ending.wants_hangup(t), t)

    def test_no_more_calls(self):
        for t in ["Стоп", "Не звоните", "Тоқта", "Маған қоңырау шалмаңыз"]:
            self.assertTrue(ending.NO_MORE_CALLS.search(t), t)
        self.assertFalse(ending.NO_MORE_CALLS.search("Хватит, спасибо"))

    def test_closing_after_goodbye(self):
        for t in ["Ок", "Спасибо, до свидания", "Рақмет, сау болыңыз", "Жарайды", "Иә, рахмет", "Ага, пока"]:
            self.assertTrue(ending.is_closing(t), t)
        for t in ["Подождите, а цена?", "Тағы бір сұрақ бар", ""]:
            self.assertFalse(ending.is_closing(t), t)

    def test_farewell(self):
        for t in ["Хорошо, до свидания.", "Спасибо, всего доброго!", "Жарайды, сау болыңыз.", "Көріскенше!"]:
            self.assertTrue(ending.FAREWELL.search(t), t)
        self.assertFalse(ending.FAREWELL.search("До свидания мы ещё не дошли, сначала адрес"))

    def test_spoken(self):
        self.assertEqual(ending.spoken('Всего доброго. <metadata>{command: "end_call"}</metadata>'),
                         ("Всего доброго.", True))
        self.assertEqual(ending.spoken("Слушаю вас"), ("Слушаю вас", False))


if __name__ == "__main__":
    unittest.main(verbosity=1)
