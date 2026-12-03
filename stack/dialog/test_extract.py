#!/usr/bin/env python3
"""python3 -I stack/dialog/test_extract.py: level 1 of the dialog core (extract.py) with canned model answers."""
import json, pathlib, sys, unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import extract as x  # noqa: E402


def dialog(*pairs):
    """("a"|"p", text)... -> Chatwoot-like turns with ids 1, 2, ..."""
    return [{"id": i, "who": "assistant" if who == "a" else "person", "text": t} for i, (who, t) in enumerate(pairs, 1)]


def answer(**kw):
    d = {"role": "", "role_quote": "", "house": "", "house_quote": "", "apartments": 0, "apartments_quote": ""}
    d.update(kw)
    return json.dumps(d, ensure_ascii=False)


def run(turns, model, since=0, known=None):
    return x.extract(turns, since, known or {}, lambda system, user, schema: model)


class Extract(unittest.TestCase):
    def test_full_message(self):
        t = dialog(("a", "Подскажите, вы председатель ОСИ или жилец?"),
                   ("p", "Я председатель ОСИ, у нас Абая 10, Астана, в доме 120 квартир"))
        p, changed = run(t, answer(role="CHAIRMAN", role_quote="Я председатель ОСИ", house="Абая 10, Астана",
                                   house_quote="у нас Абая 10, Астана", apartments=120,
                                   apartments_quote="в доме 120 квартир"))
        self.assertEqual(changed, ["role", "house", "apartments"])
        self.assertEqual(p["role"]["value"], "CHAIRMAN")
        self.assertEqual(p["house"]["message_id"], 2)
        self.assertEqual(x.summary(p), "Роль: председатель ОСИ; дом: Абая 10, Астана; квартир: 120")

    def test_quote_must_be_in_a_new_person_message(self):
        t = dialog(("p", "Я председатель"), ("a", "Сколько квартир в доме?"), ("p", "Не помню"))
        p, changed = run(t, answer(role="CHAIRMAN", role_quote="Я председатель"), since=1)
        self.assertEqual(changed, [], "an old message is context, not a new fact")
        p, changed = run(t, answer(apartments=120, apartments_quote="Сколько квартир в доме?"), since=1)
        self.assertEqual(changed, [], "the assistant's words are never the person's facts")

    def test_invented_values(self):
        t = dialog(("p", "Мы из ЖК Нурсая"))
        _, changed = run(t, answer(house="ЖК Нурсая, Астана", house_quote="Мы из ЖК Нурсая"))
        self.assertEqual(changed, [], "city added by the model")
        _, changed = run(t, answer(house="ЖК Нурсая", house_quote="Мы из ЖК Нурсая"))
        self.assertEqual(changed, ["house"])
        _, changed = run(t, answer(role="CHAIRMAN", role_quote="Мы из ЖК Нурсая"))
        self.assertEqual(changed, [], "no role word in the quote")
        ok = lambda house, quote, asked="": x.house_supported(house, quote, x.norm(asked))
        self.assertTrue(ok("Туран 12", "Дом 12 по Туран"), "the person's words in another order")
        self.assertFalse(ok("Туран 14", "Дом 12 по Туран"))
        self.assertFalse(ok("Алматы", "у нас 4 дома в Алматы"), "a city is not a house")
        self.assertTrue(ok("Хайвилл", "Хайвилл", "В каком доме или ЖК вы живёте?"))
        self.assertTrue(ok("Нурсая", "ЖК Нурсая, второй блок"))
        self.assertTrue(ok("Сарыарқа көшесі 5 үй", "Сарыарқа көшесі 5 үйде тұрамын"), "Kazakh ending")
        self.assertFalse(ok("Абая 1", "Абая 10"), "a number is exact")
        self.assertFalse(ok("г. Астана", "Мы в г. Астана, дом новый"))
        self.assertTrue(ok("Астана, Абая 10", "Астана, Абая 10"))
        self.assertTrue(ok("Кенесары 40", "Кенесары 40"))

    def test_role_checks(self):
        ok = lambda role, quote, asked="": x.role_supported(role, quote, x.norm(asked))
        self.assertTrue(ok("CHAIRMAN", "я председатель"))
        self.assertTrue(ok("CHAIRMAN", "Мен үйдің төрағасымын"))
        self.assertFalse(ok("CHAIRMAN", "я не председатель"))
        self.assertFalse(ok("CHAIRMAN", "төраға емеспін"))
        self.assertFalse(ok("CHAIRMAN", "наш председатель не отвечает"))
        self.assertFalse(ok("CHAIRMAN", "у нас председатель ничего не делает"))
        self.assertTrue(ok("CHAIRMAN", "наш дом, я председатель"))
        self.assertTrue(ok("UK", "Мы УК, обслуживаем три дома"))
        self.assertFalse(ok("UK", "звук плохой"))
        self.assertFalse(ok("COUNCIL", "посоветуйте что-нибудь"))
        self.assertTrue(ok("COUNCIL", "я в совете дома"))
        self.assertTrue(ok("TENANT", "я снимаю квартиру"))
        self.assertTrue(ok("RESIDENT", "просто жилец"))
        self.assertTrue(ok("RESIDENT", "Мен тұрғынмын"))

    def test_owner_without_the_word_is_resident(self):
        t = dialog(("p", "Живу в 45 квартире, лифт опять сломан"))
        p, changed = run(t, answer(role="OWNER", role_quote="Живу в 45 квартире"))
        self.assertEqual((changed, p["role"]["value"]), (["role"], "RESIDENT"))
        _, changed = run(t, answer(role="CHAIRMAN", role_quote="Живу в 45 квартире"))
        self.assertEqual(changed, [], "only owner and tenant narrow down to resident")

    def test_yes_to_one_role_question(self):
        ok = lambda role, quote, asked: x.role_supported(role, quote, x.norm(asked))
        self.assertTrue(ok("CHAIRMAN", "да", "Вы председатель ОСИ?"))
        self.assertTrue(ok("CHAIRMAN", "Иә", "Сіз ОСИ төрағасысыз ба?"))
        self.assertFalse(ok("CHAIRMAN", "да", "Вы председатель или жилец?"), "«да» to an either-or says nothing")
        self.assertFalse(ok("CHAIRMAN", "да", "Хотите узнать подробнее?"))
        t = dialog(("a", "Вы председатель ОСИ?"), ("p", "Да"))
        _, changed = run(t, answer(role="CHAIRMAN", role_quote="Да"))
        self.assertEqual(changed, ["role"])
        t = dialog(("a", "Вы председатель ОСИ?"), ("p", "Секунду"), ("p", "Да"))
        _, changed = run(t, answer(role="CHAIRMAN", role_quote="Да"))
        self.assertEqual(changed, [], "the person spoke in between: «да» may answer something else")

    def test_apartments(self):
        ok = lambda n, quote, asked="": x.apartments_supported(n, quote, x.norm(asked))
        self.assertTrue(ok(120, "в доме 120 квартир"))
        self.assertTrue(ok(1200, "1 200 квартир"))
        self.assertTrue(ok(120, "120", "Сколько квартир в доме?"))
        self.assertTrue(ok(64, "үйде 64 пәтер"))
        self.assertFalse(ok(120, "дом 120"), "a house number is not the apartment count")
        self.assertFalse(ok(45, "живу в 45 квартире"))
        self.assertFalse(ok(45, "квартира 45"))
        self.assertFalse(ok(45, "45-пәтерде тұрамын"))
        self.assertTrue(ok(100, "около ста квартир"))
        self.assertTrue(ok(120, "сто двадцать квартир"))
        self.assertTrue(ok(240, "в доме двести сорок квартир"))
        self.assertTrue(ok(120, "үйде жүз жиырма пәтер"))
        self.assertTrue(ok(200, "екі жүз пәтер"))
        self.assertTrue(ok(1200, "тысяча двести квартир"))
        self.assertFalse(ok(120, "около ста квартир"), "a word number is exact too")
        self.assertTrue(ok(120, "дом 5, 120 квартир"))

    def test_number_words(self):
        self.assertEqual(x.number_words("около ста двадцати квартир"), {120})
        self.assertEqual(x.number_words("двести и ещё сорок"), {200, 40})
        self.assertEqual(x.number_words("мың екі жүз"), {1200})
        self.assertEqual(x.number_words("спасибо большое"), set())
        self.assertTrue(x.worth_asking(dialog(("p", "у нас около ста")), 0))

    def test_correction_replaces(self):
        known = {"apartments": {"value": 57, "quote": "57 квартир", "message_id": 2}}
        t = dialog(("p", "57 квартир"), ("a", "Записал"), ("p", "Ой, ошибся, 228 квартир"))
        p, changed = run(t, answer(apartments=228, apartments_quote="228 квартир"), since=2, known=known)
        self.assertEqual((changed, p["apartments"]["value"]), (["apartments"], 228))
        p, changed = run(t, answer(apartments=57, apartments_quote="57 квартир"), since=2, known=known)
        self.assertEqual(changed, [], "the old message is not new")

    def test_operator_role_stays(self):
        """A role the operator set (/role) is not replaced by the person's words; their other facts still count."""
        known = {"role": {"value": "CHAIRMAN", "quote": "", "message_id": None, "source": "operator", "by": "Оля"}}
        t = dialog(("p", "Я просто жилец, дом Абая 10, 120 квартир"))
        p, changed = run(t, answer(role="RESIDENT", role_quote="Я просто жилец", apartments=120,
                                   apartments_quote="120 квартир"), known=known)
        self.assertEqual((changed, p["role"]["value"], p["apartments"]["value"]), (["apartments"], "CHAIRMAN", 120))

    def test_same_value_is_no_change(self):
        known = {"role": {"value": "CHAIRMAN", "quote": "председатель", "message_id": 1}}
        t = dialog(("p", "председатель"), ("p", "Я же сказал, председатель"))
        _, changed = run(t, answer(role="CHAIRMAN", role_quote="председатель"), since=1, known=known)
        self.assertEqual(changed, [])

    def test_bad_model_output(self):
        t = dialog(("p", "Я председатель"))
        for bad in ["", "not json", "[]", answer(role="KING", role_quote="Я председатель"),
                    answer(apartments="много", apartments_quote="Я председатель"),
                    answer(apartments=99999, apartments_quote="Я председатель")]:
            self.assertEqual(run(t, bad)[1], [], bad)

    def test_gate(self):
        self.assertTrue(x.worth_asking(dialog(("p", "Я председатель")), 0))
        self.assertTrue(x.worth_asking(dialog(("p", "у нас 120")), 0))
        self.assertTrue(x.worth_asking(dialog(("a", "Вы председатель ОСИ?"), ("p", "да")), 0))
        self.assertFalse(x.worth_asking(dialog(("a", "Рассказать подробнее?"), ("p", "да, интересно")), 0))
        self.assertFalse(x.worth_asking(dialog(("p", "Я председатель"), ("p", "спасибо")), 1))

    def test_from_chatwoot(self):
        msgs = [{"id": 5, "message_type": 1, "content": "Здравствуйте!", "private": False},
                {"id": 7, "message_type": 0, "content": "Я председатель", "private": False},
                {"id": 6, "message_type": 1, "content": "заметка менеджеру", "private": True},
                {"id": 8, "message_type": 2, "content": "Диалог назначен"},
                {"id": 9, "message_type": 0, "content": None}]
        self.assertEqual([(t["id"], t["who"]) for t in x.from_chatwoot(msgs)], [(5, "assistant"), (7, "person")])

    def test_voice_note(self):
        heard = {"id": 10, "message_type": 0, "content": "", "attachments": [
            {"file_type": "audio", "meta": {"transcribed_text": "Я председатель, у нас 120 квартир"}}]}
        waiting = {"id": 11, "message_type": 0, "content": None, "attachments": [{"file_type": "audio", "meta": {}}]}
        photo = {"id": 12, "message_type": 0, "content": "Вот объявление", "attachments": [{"file_type": "image"}]}
        self.assertEqual([t["text"] for t in x.from_chatwoot([heard, waiting, photo])],
                         ["Я председатель, у нас 120 квартир", "Вот объявление"])
        self.assertTrue(x.unheard_audio([heard, waiting], 10))
        self.assertFalse(x.unheard_audio([heard, waiting], 11), "already read")
        self.assertFalse(x.unheard_audio([heard, photo], 0))

    def test_prompt_marks_only_new_person_messages(self):
        t = dialog(("p", "старое"), ("a", "вопрос"), ("p", "новое"))
        _, user = x.build_prompt(t, 1, {"role": {"value": "OWNER"}})
        self.assertIn("Уже известно: Роль: собственник", user)
        self.assertIn("NEW Человек: новое", user)
        self.assertNotIn("NEW Человек: старое", user)
        self.assertNotIn("NEW Помощник", user)


if __name__ == "__main__":
    unittest.main(verbosity=1)
