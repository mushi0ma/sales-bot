#!/usr/bin/env python3
"""python3 -I stack/orchestrator/test_cards.py: what an event writes to Twenty, against a fake GraphQL (no network)."""
import pathlib, sys, unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import cards  # noqa: E402


class FakeTwenty:
    def __init__(self, person=None, notes=()):
        self.person, self.notes, self.calls = person, list(notes), []

    def __call__(self, query, variables=None):
        self.calls.append((query.split("(")[0].split("{")[-1].strip() or query[:40], variables))
        if "people(" in query:
            return {"people": {"edges": [{"node": self.person}] if self.person else []}}
        if "opportunities(" in query:
            return {"opportunities": {"edges": []}}
        if "noteTargets(" in query:
            return {"noteTargets": {"edges": [{"node": {"note": n}} for n in self.notes]}}
        for m in ("updatePerson", "createPerson", "createNote", "createNoteTarget", "destroyNote",
                  "createOpportunity"):
            if m + "(" in query:
                return {m: {"id": f"{m}-1"}}
        raise AssertionError(query)


def ev(type, **data):
    return {"v": 1, "id": "e-1", "type": type, "at": 0, "source": "group-watcher", "key": "cw:31",
            "resident": {"cw_contact_id": 31, "name": "Т"}, "house": None, "data": data}


class Cards(unittest.TestCase):
    def setUp(self):
        self.old = cards.gql

    def tearDown(self):
        cards.gql = self.old

    def updates(self, fake):
        return [v["d"] for q, v in fake.calls if v and "d" in v and isinstance(v["d"], dict) and "id" in v
                and "lastTouchAt" in v["d"]]

    def test_profile_fills_and_corrects(self):
        fake = FakeTwenty(person={"id": "p1", "companyId": None, "optOut": False, "residentRole": "OWNER", "phones": {}})
        cards.gql = fake
        cards.apply(ev("profile.updated", role="CHAIRMAN", stated_house="Абая 10", apartments=120,
                       profile="Роль: председатель ОСИ", quotes={"role": "Я председатель"}))
        [d] = self.updates(fake)
        self.assertEqual((d["residentRole"], d["statedHouse"], d["apartments"]), ("CHAIRMAN", "Абая 10", 120),
                         "the person's own words correct the role")

    def test_call_does_not_overwrite_role(self):
        fake = FakeTwenty(person={"id": "p1", "companyId": None, "optOut": False, "residentRole": "OWNER", "phones": {}})
        cards.gql = fake
        cards.apply(ev("call.ended", role="CHAIRMAN", direction="in"))
        [d] = self.updates(fake)
        self.assertNotIn("residentRole", d)

    def test_qualified_moves_the_card(self):
        fake = FakeTwenty(person={"id": "p1", "companyId": None, "optOut": False, "residentRole": "CHAIRMAN",
                                  "phones": {}})
        cards.gql = fake
        out = cards.apply(ev("lead.qualified", service="online_voting", service_name="Онлайн-голосование",
                             profile="Роль: председатель ОСИ; квартир: 120", stage="QUALIFIED"))
        self.assertEqual(out["stage"], [None, "QUALIFIED"])

    def test_optout_erases_what_they_said(self):
        fake = FakeTwenty(person={"id": "p1", "companyId": None, "optOut": False, "residentRole": "CHAIRMAN",
                                  "phones": {}},
                          notes=[{"id": "n1", "title": "Со слов человека: Роль: председатель ОСИ"},
                                 {"id": "n2", "title": "Потребность в группе: Онлайн-голосование"}])
        cards.gql = fake
        cards.apply(ev("optout", where="dm"))
        [d] = self.updates(fake)
        self.assertEqual((d["optOut"], d["residentRole"], d["statedHouse"], d["apartments"]),
                         (True, "UNKNOWN", None, None))
        destroyed = [v["id"] for q, v in fake.calls if v and set(v) == {"id"} and q.startswith("mutation")]
        self.assertEqual(destroyed, ["n1"], "only the profile notes, the rest of the timeline stays")
        cleared = [v["d"] for q, v in fake.calls if v and "d" in v and "buyerScore" in v["d"]]
        self.assertEqual(cleared, [{"buyerScore": None, "buyerTier": None, "portraitAt": None}])

    def test_portrait_replaces_its_note(self):
        fake = FakeTwenty(person={"id": "p1", "companyId": None, "optOut": False, "residentRole": "CHAIRMAN",
                                  "phones": {}},
                          notes=[{"id": "n1", "title": "Портрет жильца: рейтинг 40 из 100"},
                                 {"id": "n2", "title": "Потребность в группе: Онлайн-голосование"}])
        cards.gql = fake
        out = cards.apply(ev("portrait.updated", score=79, tier="HOT", markdown="**Рейтинг покупателя:** 79"))
        self.assertEqual(out["score"], 79)
        fields = [v["d"] for q, v in fake.calls if v and "d" in v and "buyerScore" in v["d"]]
        self.assertEqual((fields[0]["buyerScore"], fields[0]["buyerTier"]), (79, "HOT"))
        destroyed = [v["id"] for q, v in fake.calls if v and set(v) == {"id"} and q.startswith("mutation")]
        self.assertEqual(destroyed, ["n1"], "the old portrait goes, the timeline stays")
        notes = [v["d"]["title"] for q, v in fake.calls if v and "d" in v and "title" in v["d"]]
        self.assertEqual(notes, ["Портрет жильца: рейтинг 79 из 100"])
        self.assertFalse([1 for q, v in fake.calls if v and "d" in v and "stage" in v["d"]], "no stage change")


if __name__ == "__main__":
    unittest.main(verbosity=1)
