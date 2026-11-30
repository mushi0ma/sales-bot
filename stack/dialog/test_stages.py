#!/usr/bin/env python3
"""python3 -I stack/dialog/test_stages.py: level 2 of the dialog core (stages.py)."""
import pathlib, sys, unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import stages as s  # noqa: E402


def p(**facts):
    return {k: {"value": v, "quote": "", "message_id": 1} for k, v in facts.items()}


class Stages(unittest.TestCase):
    def test_stage(self):
        self.assertEqual(s.stage({}), "ROLE_UNKNOWN")
        self.assertEqual(s.stage(p(apartments=120)), "ROLE_UNKNOWN", "a house without a role is not a buyer yet")
        self.assertEqual(s.stage(p(role="OWNER", apartments=120)), "RESIDENT")
        self.assertEqual(s.stage(p(role="CHAIRMAN")), "DECIDER")
        self.assertEqual(s.stage(p(role="UK", house="Абая 10")), "QUALIFIED")
        self.assertEqual(s.stage(p(role="COUNCIL", apartments=64)), "QUALIFIED")

    def test_missing(self):
        self.assertEqual(s.missing({}), ["role"])
        self.assertEqual(s.missing(p(role="CHAIRMAN")), ["apartments", "house"])
        self.assertEqual(s.missing(p(role="CHAIRMAN", house="Абая 10")), ["apartments"])
        self.assertEqual(s.missing(p(role="RESIDENT")), [])

    def test_events(self):
        self.assertEqual(s.events(p(role="CHAIRMAN"), p(role="CHAIRMAN", apartments=120)), ["lead.qualified"])
        self.assertEqual(s.events({}, p(role="CHAIRMAN", apartments=120)), ["lead.qualified"], "all in one message")
        self.assertEqual(s.events(p(role="CHAIRMAN", apartments=57), p(role="CHAIRMAN", apartments=228)), [],
                         "a correction is not a second qualification")
        self.assertEqual(s.events(p(role="CHAIRMAN", apartments=57), p(role="OWNER", apartments=57)), [])
        self.assertEqual(s.events({}, p(role="RESIDENT")), [])


if __name__ == "__main__":
    unittest.main(verbosity=1)
