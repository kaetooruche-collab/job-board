"""Real postings that once broke the classifier. Add an entry every time a new kind of bug is found."""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
from classify import classify_listing, feed_decision  # noqa: E402
from fetch_jobs import recruitee_location, recruitee_salary  # noqa: E402
from pay_text import pay_from_text  # noqa: E402

CASES = json.loads((ROOT / "tests" / "fixtures" / "regressions.json").read_text(encoding="utf-8"))


class Regressions(unittest.TestCase):
    def test_every_fixture(self):
        for c in CASES:
            with self.subTest(c["name"]):
                # a Recruitee fixture keeps the offer's own location list; the location goes through the real reader
                loc = recruitee_location(c["recruitee_offer"]) if "recruitee_offer" in c else c.get("location", "")
                r = classify_listing(c["title"], loc, c["description"], hint=c.get("hint"), remote_feed=c.get("remote_feed", False))
                e, notes, ex = r["eligibility"], " | ".join(r["eligibility"]["notes"]), c["expect"]
                if "pay" in ex:
                    self.assertEqual(pay_from_text(c["description"]), ex["pay"])
                if "type_not" in ex:
                    self.assertNotEqual(e["type"], ex["type_not"])
                if "label_not" in ex:
                    self.assertNotEqual(e["label"], ex["label_not"])
                if ex.get("not_published"):
                    self.assertNotEqual(feed_decision(r)[0], "publish")
                for t in ex.get("types_absent", []):
                    self.assertNotIn(t, r["employmentTypes"])
                if "level" in ex:
                    self.assertEqual(r["experience"]["level"], ex["level"])
                if "label" in ex:
                    self.assertEqual(e["label"], ex["label"])
                for s in ex.get("note_absent", []):
                    self.assertNotIn(s, notes)
                for s in ex.get("note_present", []):
                    self.assertIn(s, notes)
                for country in ex.get("countries_exclude", []):
                    self.assertNotIn(country, e["countries"])
                for region in ex.get("regions_exclude", []):
                    self.assertNotIn(region, e["regions"])
                for region in ex.get("regions_include", []):
                    self.assertIn(region, e["regions"])
                for country in ex.get("countries_include", []):
                    self.assertIn(country, e["countries"])



class RecruiteePay(unittest.TestCase):
    """Recruitee's own pay field (Monday audit 30 Nov 2026: Kodland's Türkiye role stated 24.500-34.500 TL a month and
    its card said "Not stated")."""

    def test_complete_field_is_shown(self):
        offer = {"salary": {"max": "34500", "min": "24500", "period": "month", "currency": "TRY"}}  # Kodland, real field
        self.assertEqual(recruitee_salary(offer), "TRY 24,500–34,500/mo")

    def test_field_without_period_is_not_shown(self):
        offer = {"salary": {"max": "45", "min": "45", "period": None, "currency": "USD"}}  # TransPerfect, real field
        self.assertIsNone(recruitee_salary(offer))

    def test_empty_field(self):
        self.assertIsNone(recruitee_salary({"salary": {"max": None, "min": None, "period": None, "currency": None}}))
        self.assertIsNone(recruitee_salary({}))

if __name__ == "__main__":
    unittest.main()
