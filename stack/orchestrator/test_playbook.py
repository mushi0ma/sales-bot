#!/usr/bin/env python3
"""python3 -I stack/orchestrator/test_playbook.py: analyst layer 3 without agents, Twenty or a model."""
import json, os, pathlib, sys, tempfile, unittest

HERE = pathlib.Path(__file__).resolve().parent
os.environ.setdefault("CATALOG_PATH", str(HERE.parent / "group-watcher" / "services.json"))
os.environ.setdefault("CAMPAIGNS_PATH", str(HERE.parent / "voice" / "campaigns.json"))
os.environ.setdefault("DB_PATH", os.path.join(tempfile.mkdtemp(), "p.db"))
sys.path.insert(0, str(HERE))
import review as rv  # noqa: E402
import playbook as pb  # noqa: E402

BASE = "Ты продавец e-KNOT.\n\n1. Пиши коротко."


class FakeAgents:
    def __init__(self):
        self.prompt, self.patches = BASE, []

    def __call__(self, method, path, body=None):
        if method == "GET" and path == "/v1/agents":
            return 200, {"items": [{"id": 2, "name": pb.SELLER}]}
        if method == "GET":
            return 200, {"systemPrompt": self.prompt}
        self.patches.append(body)
        self.prompt = body["systemPrompt"]
        return 200, {}


def review_row(ref, lesson, mistakes=(), weak=None):
    agent = {k: 4 for k in rv.AGENT}
    agent.update(weak or {})
    r = rv.normalize({"agent": agent, "techniques": [], "objections": [], "client": {}, "lesson": lesson,
                      "mistakes": list(mistakes), "case": {"outcome": "UNRESOLVED", "summary": "s"}})
    rv.save("dm", str(ref), 7, "f", r, conv_id=ref)


class Playbook(unittest.TestCase):
    def setUp(self):
        for t in ("playbook_rules", "playbook_versions", "playbook_curation", "reviews", "ratings"):
            rv.DB.execute(f"DELETE FROM {t}")
        self.agents, self.old = FakeAgents(), (pb.agents, pb.cards.TWENTY_KEY)
        pb.agents, pb.cards.TWENTY_KEY = self.agents, ""

    def tearDown(self):
        pb.agents, pb.cards.TWENTY_KEY = self.old

    def test_block_roundtrip(self):
        p = BASE + pb.block(["Правило А", "Правило Б"])
        self.assertIn("- Правило Б\n" + pb.END, p)
        self.assertEqual(pb.strip_block(p), BASE)
        self.assertEqual(pb.strip_block(BASE), BASE)
        self.assertEqual(pb.block([]), "")

    def test_allowed(self):
        self.assertIsNone(pb.allowed("Когда спрашивают цену, сначала узнай роль.", []))
        for bad in ["Называй цену 25 000 тенге сразу", "Гарантируй кворум", "Обещай звонок в ближайшее время",
                    "x" * 251, ""]:
            self.assertIsNotNone(pb.allowed(bad, []), bad)
        self.assertEqual(pb.allowed("Когда спрашивают цену — узнай роль", ["когда спрашивают цену, узнай роль"]),
                         "уже есть")

    def test_curate_decide_apply_rollback(self):
        review_row(124, "Спрашивай число квартир до расчёта.", ["[3] назвал цену, не зная размер дома"],
                   {"discovery": 2})
        review_row(125, "Узнавай размер дома до цены.", weak={"discovery": 1})
        rv.DB.execute("INSERT INTO ratings (review_id, kind, ref, rater_id, human, judge, comment, at) "
                      "VALUES (1, 'dm', '124', 4, 2, 4.0, 'не спросил квартиры', 0)")
        seen = {}

        def call(body):
            seen["user"] = body["messages"][1]["content"]
            return json.dumps({"proposals": [
                {"op": "add", "target": 0, "text": "Когда спрашивают цену, сначала спроси число квартир.",
                 "why": "в двух диалогах цена без размера дома", "evidence": ["dm-124", "dm-125"]},
                {"op": "add", "target": 0, "text": "Обещай ответ менеджера в ближайшее время.", "why": "",
                 "evidence": []},
                {"op": "edit", "target": 999, "text": "x", "why": "", "evidence": []}]})

        ids = pb.curate(call)
        self.assertEqual(len(ids), 1, "a promised time and an edit of an unknown rule are dropped")
        self.assertIn("оператор: 2 из 5, «не спросил квартиры»", seen["user"])
        self.assertIn("слабо: выявление потребности 2", seen["user"])
        self.assertIn("Ты продавец e-KNOT", seen["user"], "the curator sees the seller's prompt")
        self.assertEqual(pb.curate(call), [], "no new reviews: nothing to do")
        self.assertEqual(self.agents.patches, [], "a proposal changes nothing until a person approves it")

        v1 = pb.decide(ids[0], True, "тест")
        self.assertEqual(v1, 1)
        self.assertTrue(self.agents.prompt.startswith(BASE))
        self.assertIn("- Когда спрашивают цену, сначала спроси число квартир.", self.agents.prompt)

        review_row(126, "урок")
        rule_id = pb.active()[0][0]
        ids = pb.curate(lambda body: json.dumps({"proposals": [
            {"op": "edit", "target": rule_id, "text": "Перед расчётом спроси число квартир и город.", "why": "w",
             "evidence": ["dm-126"]}]}))
        pb.decide(ids[0], True, "тест")
        self.assertEqual([t for _, t in pb.active()], ["Перед расчётом спроси число квартир и город."])
        self.assertNotIn("сначала спроси число квартир.", self.agents.prompt, "the edited rule replaced the old")
        self.assertEqual(self.agents.prompt.count(pb.START), 1)

        pb.rollback()
        self.assertEqual([t for _, t in pb.active()], ["Когда спрашивают цену, сначала спроси число квартир."])
        self.assertIn("сначала спроси число квартир.", self.agents.prompt)

        review_row(127, "урок")
        ids = pb.curate(lambda body: json.dumps({"proposals": [
            {"op": "add", "target": 0, "text": "Предлагай демо председателю.", "why": "w", "evidence": []}]}))
        self.assertIsNone(pb.decide(ids[0], False, "тест"))
        self.assertEqual(len(pb.active()), 1, "a rejected proposal never reaches the prompt")
        e = pb.effect()
        self.assertEqual((e["version"], e["rules"], e["pending"]), (3, 1, 0))
        self.assertEqual(pb.retire(pb.active()[0][0], "тест"), 4)
        self.assertEqual(pb.strip_block(self.agents.prompt), BASE)
        self.assertNotIn(pb.START, self.agents.prompt, "no rules: no block")

    def test_sync_reads_tasks(self):
        review_row(130, "урок")
        pb.curate(lambda body: json.dumps({"proposals": [
            {"op": "add", "target": 0, "text": "Правило один.", "why": "w", "evidence": []},
            {"op": "add", "target": 0, "text": "Правило два.", "why": "w", "evidence": []},
            {"op": "add", "target": 0, "text": "Правило три.", "why": "w", "evidence": []}]}))
        ids = [p[0] for p in pb.pending()]
        for i, task in zip(ids, ("t1", "t2", "t3")):
            rv.DB.execute("UPDATE playbook_rules SET task_id=? WHERE id=?", (task, i))
        old = (pb.cards.gql, pb.cards.TWENTY_KEY)
        pb.cards.TWENTY_KEY = "k"
        pb.cards.gql = lambda q, v=None: {"tasks": {"edges": [{"node": {"id": "t1", "status": "DONE"}},
                                                              {"node": {"id": "t3", "status": "TODO"}}]}}
        try:
            self.assertEqual(pb.sync(), [(ids[0], "approved"), (ids[1], "rejected")])
        finally:
            pb.cards.gql, pb.cards.TWENTY_KEY = old
        self.assertEqual([t for _, t in pb.active()], ["Правило один."])
        self.assertEqual([p[3] for p in pb.pending()], ["Правило три."], "an open task waits")


if __name__ == "__main__":
    unittest.main(verbosity=1)
