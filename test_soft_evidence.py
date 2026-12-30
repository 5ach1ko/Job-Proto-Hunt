"""Fictional offline examples for soft_evidence."""
import unittest

from soft_evidence import soft_matches


class SoftEvidenceTests(unittest.TestCase):
    def test_order_weight_and_case(self):
        labels = ["Adaptability", "Problem solving", "Communication",
                  "Attention to detail", "Stakeholder management", "Time management",
                  "Presentation", "Critical thinking", "Leadership", "Collaboration"]
        jd = ", ".join(labels) + ". Teamwork and collaboration."
        rows = soft_matches(jd, jd.upper())
        self.assertEqual([r["name"] for r in rows], labels)
        self.assertEqual([r["weight"] for r in rows], [1, 2, 2, 1, 2, 1, 1, 1, 1, 2])
        for row in rows:
            self.assertIs(type(row["weight"]), int)
            self.assertIs(row["exact"], True)
            self.assertIn(row["jd"], jd)
            self.assertIn(row["resume"], jd.upper())

    def test_behavior_is_not_literal(self):
        for name, resume in [
            ("Communication", "Explained complex findings to clients."),
            ("Stakeholder management", "Gathered requirements from business stakeholders."),
            ("Problem solving", "Resolved recurring data quality issues."),
            ("Collaboration", "Worked across departments."),
            ("Attention to detail", "Reviewed reports for accuracy."),
            ("Adaptability", "Adapted quickly to changing priorities."),
            ("Time management", "Met tight deadlines."),
            ("Presentation", "Presented results to directors."),
            ("Leadership", "Led a team of analysts."),
            ("Critical thinking", "Challenged underlying assumptions."),
        ]:
            with self.subTest(name=name):
                row, = soft_matches(name, resume)
                self.assertEqual(row["name"], name)
                self.assertTrue(row["resume"])
                self.assertIn(row["resume"], resume)
                self.assertIs(row["exact"], False)

    def test_aliases(self):
        for jd, resume in [
            ("Teamwork", "Cross-functional collaboration"),
            ("Stakeholder engagement", "Stakeholder management"),
            ("Problem-solving", "Problem solving"),
            ("Communication", "Communicated effectively with clients"),
        ]:
            with self.subTest(jd=jd):
                row, = soft_matches(jd, resume)
                self.assertTrue(row["resume"])
                self.assertIs(row["exact"], False)

    def test_later_literal_wins_without_reordering(self):
        rows = soft_matches("Teamwork. Leadership. Collaboration.",
                            "Worked across teams. COLLABORATION.")
        self.assertEqual(rows[0], dict(name="Collaboration", jd="Collaboration",
                                       resume="COLLABORATION", weight=2, exact=True))
        self.assertEqual(rows[1]["resume"], "")
        self.assertIs(rows[1]["exact"], False)

    def test_empty_and_ordinary_words(self):
        vague = "I manage a file. Our team recorded each detail. Stakeholders attend."
        self.assertEqual(soft_matches(vague, vague), [])
        self.assertEqual(soft_matches("  ", "Leadership"), [])
        for resume in ("", "  ", vague):
            row, = soft_matches("Teamwork", resume)
            self.assertEqual(row["resume"], "")
            self.assertIs(row["exact"], False)

    def test_negative_in_both_inputs(self):
        for neg in ["No leadership or teamwork required.",
                    "Leadership and teamwork are not required.",
                    "I have never led a team.",
                    "We do not require candidates to demonstrate leadership.",
                    "Leadership experience: none.",
                    "I lack experience in teamwork.",
                    "I haven't worked across teams.",
                    "Teamwork isn't necessary."]:
            with self.subTest(neg=neg):
                self.assertEqual(soft_matches(neg, "Leadership and teamwork"), [])
                for row in soft_matches("Leadership and teamwork", neg):
                    self.assertEqual(row["resume"], "")
                    self.assertIs(row["exact"], False)

    def test_scoped_negation(self):
        rows = soft_matches("No leadership required, but teamwork is essential.",
                            "No teamwork experience. Collaborated with designers.")
        row, = rows
        self.assertEqual(row["name"], "Collaboration")
        self.assertIs(row["exact"], False)
        self.assertEqual(row["resume"], "Collaborated with designers")
        self.assertEqual(len(soft_matches("Not only leadership but also teamwork", "")), 2)

    def test_long_contiguous_snippets(self):
        jd = "Intro " * 90 + "stakeholder engagement" + " context" * 100
        resume = "Background " * 130 + "STAKEHOLDER ENGAGEMENT"
        row, = soft_matches(jd, resume)
        for field, text in [("jd", jd), ("resume", resume)]:
            self.assertIn(row[field], text)
            self.assertLessEqual(len(row[field]), 240)
            self.assertIn("stakeholder engagement", row[field].lower())
        self.assertIs(row["exact"], True)

    def test_gpt_reported_regex_and_negation_regressions(self):
        row, = soft_matches("Teamwork", "")
        self.assertEqual(row["name"], "Collaboration")
        self.assertEqual(row["weight"], 2)
        self.assertEqual(row["resume"], "")
        self.assertIs(row["exact"], False)
        row, = soft_matches("Problem solving", "")
        self.assertEqual(row["name"], "Problem solving")
        self.assertEqual(row["weight"], 2)
        row, = soft_matches("Stakeholder engagement", "")
        self.assertEqual(row["name"], "Stakeholder management")
        self.assertEqual(row["weight"], 2)
        self.assertEqual(
            soft_matches("Leadership and teamwork are not required.", ""), [])
        for text in ("Teamwork isn't necessary.", "Teamwork is not required.",
                     "Leadership and teamwork are not necessary."):
            with self.subTest(text=text):
                self.assertEqual(soft_matches(text, ""), [])

    def test_gpt_reported_exact_and_negation_regressions(self):
        row, = soft_matches("Collaboration", "Cross-functional collaboration")
        self.assertEqual(row["name"], "Collaboration")
        self.assertIs(row["exact"], True)
        self.assertIn("collaboration", row["resume"].lower())
        self.assertIn(row["resume"], "Cross-functional collaboration")
        self.assertIn("Collaboration", row["jd"])

        for jd, resume in [
            ("Leadership", "Leadership: no experience."),
            ("Leadership", "Leadership is a skill I lack."),
            ("Communication", "My communication skills are very poor."),
        ]:
            with self.subTest(resume=resume):
                row, = soft_matches(jd, resume)
                self.assertEqual(row["name"], jd)
                self.assertEqual(row["resume"], "")
                self.assertIs(row["exact"], False)

        rows = soft_matches(
            "Leadership is not required and teamwork is essential.", "Teamwork")
        row, = rows
        self.assertEqual(row["name"], "Collaboration")
        self.assertEqual(row["weight"], 2)
        self.assertEqual(row["resume"], "Teamwork")
        self.assertIs(row["exact"], True)
        self.assertIn("teamwork", row["jd"].lower())

    def test_gpt_reported_negation_regressions_round_three(self):
        for resume in ("Leadership skills are absent.",
                       "Leadership is something I lack.",
                       "Leadership is completely lacking."):
            with self.subTest(resume=resume):
                row, = soft_matches("Leadership", resume)
                self.assertEqual(row["name"], "Leadership")
                self.assertEqual(row["resume"], "")
                self.assertIs(row["exact"], False)

        row, = soft_matches(
            "Teamwork", "I lack leadership and have strong teamwork skills.")
        self.assertEqual(row["name"], "Collaboration")
        self.assertEqual(row["weight"], 2)
        self.assertIs(row["exact"], True)
        self.assertIn("teamwork", row["resume"].lower())
        self.assertIn(row["resume"],
                      "I lack leadership and have strong teamwork skills.")

        row, = soft_matches(
            "Leadership is not mandatory and teamwork is required.", "Teamwork")
        self.assertEqual(row["name"], "Collaboration")
        self.assertEqual(row["weight"], 2)
        self.assertEqual(row["resume"], "Teamwork")
        self.assertIs(row["exact"], True)
        self.assertIn("teamwork", row["jd"].lower())
