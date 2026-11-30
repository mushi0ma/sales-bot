#!/usr/bin/env python3
"""python3 -I stack/dialog/test_policy.py: level 3 of the dialog core (policy.py)."""
import pathlib, sys, unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import policy  # noqa: E402


def p(**facts):
    return {k: {"value": v, "quote": "", "message_id": 1} for k, v in facts.items()}


class Policy(unittest.TestCase):
    def test_steps_follow_the_stage(self):
        code = lambda prof, **k: policy.next_step(prof, **k)[0]
        self.assertEqual(code({}), "ASK_ROLE")
        self.assertEqual(code(p(apartments=120)), "ASK_ROLE", "a size without a role: still who are you")
        self.assertEqual(code(p(role="TENANT")), "RESIDENT")
        self.assertEqual(code(p(role="CHAIRMAN")), "ASK_SIZE")
        self.assertEqual(code(p(role="UK", house="Абая 10")), "HANDOFF")
        self.assertEqual(code(p(role="CHAIRMAN", apartments=120), opted_out=True), "")

    def test_attribute_text(self):
        a = policy.attribute(p(role="CHAIRMAN"))
        self.assertTrue(a.startswith("ASK_SIZE: ") and "квартир" in a)
        self.assertEqual(policy.attribute({}, opted_out=True), "")
        self.assertNotIn("handoff_to_human", policy.attribute({}), "no handoff before the role is known")


if __name__ == "__main__":
    unittest.main(verbosity=1)
