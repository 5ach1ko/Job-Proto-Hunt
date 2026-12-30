"""Offline fictional tests for phrase_audit.audit."""
import unittest

from phrase_audit import audit


class PhraseAuditTests(unittest.TestCase):
    def test_basic_sections_and_ratios(self):
        jd = """We are a fictional team. This intro should be ignored.

Responsibilities
Build clean data pipelines and write clear reports for teams

Requirements
Strong python sql skills and proven experience with data analysis

Benefits
Free gym membership and flexible working arrangements for everyone
"""
        resume = (
            "I build clean data pipelines and write clear reports for teams. "
            "I have strong python sql skills and proven experience with reporting tools. "
            "Free gym membership and flexible working arrangements for everyone."
        )
        result = audit(jd, resume)
        self.assertEqual(list(result.keys()), ["Responsibilities", "Requirements"])
        self.assertAlmostEqual(result["Responsibilities"], 1.0)
        # 3 distinct phrases; only the first one appears in the resume.
        self.assertAlmostEqual(result["Requirements"], 1 / 3)
        self.assertTrue(all(0.0 <= value <= 1.0 for value in result.values()))

    def test_heading_variants_case_markdown_and_tokenization(self):
        jd = """## Key Responsibilities:
Own monthly reporting packs and present clear findings

### What you'll bring
Strong analytical skills and a thoughtful collaborative mindset

## About You
Communicate clearly and enjoy collaborating across diverse teams

Qualifications
Experience with SQL, Python, and commercial analytics tools.

What you will do
Build 3 dashboards for 2024 and support 5 teams
"""
        resume = (
            "Own monthly reporting packs and present clear findings. "
            "Strong analytical skills and a thoughtful collaborative mindset. "
            "Communicate clearly and enjoy collaborating across diverse teams. "
            "Experience with sql python and commercial analytics tools. "
            "Build, 3 dashboards; for 2024 and support 5 teams."
        )
        result = audit(jd, resume)
        self.assertEqual(
            list(result.keys()),
            [
                "Key Responsibilities",
                "What you'll bring",
                "About You",
                "Qualifications",
                "What you will do",
            ],
        )
        for title, value in result.items():
            with self.subTest(title=title):
                self.assertAlmostEqual(value, 1.0)

    def test_stop_headings_ignore_later_content(self):
        jd = """Requirements
Write clear fictional reports and explain simple numbers to peers

Benefits
Enjoy healthy snacks every Friday in the cheerful fictional office
What we offer
Receive generous imaginary training budgets and flexible fictional hours
Why join us
Join a friendly imaginary team with plenty of pretend projects
About us
We are a made up company with a pretend history
About the company
This fictional company sells made up widgets to imaginary customers
Our culture
Our pretend culture values kindness curiosity and harmless fictional fun
Who we are
A small fictional group of writers and testers
How to apply
Send a fictional note to our imaginary recruiter today
Apply now
Click the pretend button and upload a fictional sample
Equal Opportunity Employer
We welcome imaginary applicants from every fictional background
Next steps
Wait for a pretend reply from our friendly fictional team
Contact us
Write to our fictional mailbox for imaginary help
Privacy
We keep pretend personal data safe in a fictional drawer
"""
        resume = "\n".join(line for line in jd.splitlines() if line.strip())
        result = audit(jd, resume)
        self.assertEqual(list(result.keys()), ["Requirements"])
        self.assertAlmostEqual(result["Requirements"], 1.0)

    def test_short_or_missing_sections(self):
        self.assertEqual(audit("", ""), {})
        self.assertEqual(
            audit("Plain fictional text without any recognizable heading.", "same"),
            {},
        )
        self.assertEqual(
            audit("Benefits\nFree pretend snacks for all fictional staff members.", ""),
            {},
        )
        # Seven words is below the 8-word phrase length: section is skipped.
        self.assertEqual(
            audit(
                "Responsibilities\none two three four five six seven",
                "one two three four five six seven",
            ),
            {},
        )
        # Eight words yields exactly one phrase.
        jd = "Responsibilities\none two three four five six seven eight"
        self.assertAlmostEqual(
            audit(jd, "one two three four five six seven eight")["Responsibilities"],
            1.0,
        )
        self.assertAlmostEqual(
            audit(jd, "one two three four five six seven")["Responsibilities"],
            0.0,
        )
        self.assertAlmostEqual(audit(jd, "")["Responsibilities"], 0.0)
        # One short section is skipped while another valid one remains.
        mixed = (
            "Responsibilities\nToo short to audit here\n"
            "Requirements\none two three four five six seven eight"
        )
        result = audit(mixed, "one two three four five six seven eight")
        self.assertEqual(list(result.keys()), ["Requirements"])
        self.assertAlmostEqual(result["Requirements"], 1.0)

    def test_distinct_phrases_and_sliding_windows(self):
        jd = (
            "Requirements\n"
            "one two three four five six seven eight "
            "one two three four five six seven eight"
        )
        resume = "one two three four five six seven eight"
        result = audit(jd, resume)
        # Repeated 8-word block has 8 distinct sliding 8-grams; only one matches.
        self.assertAlmostEqual(result["Requirements"], 1 / 8)

    def test_duplicate_heading_segments_do_not_cross_boundaries(self):
        jd = """Responsibilities
alpha bravo charlie delta echo foxtrot golf hotel
Benefits
Free pretend coffee for every fictional employee on site
Responsibilities
india juliet kilo lima mike november oscar papa
"""
        # A phrase crossing the two separate segments must not be counted.
        cross_resume = "echo foxtrot golf hotel india juliet kilo lima"
        cross_result = audit(jd, cross_resume)
        self.assertEqual(list(cross_result.keys()), ["Responsibilities"])
        self.assertAlmostEqual(cross_result["Responsibilities"], 0.0)

        first_only = audit(
            jd, "alpha bravo charlie delta echo foxtrot golf hotel"
        )
        self.assertAlmostEqual(first_only["Responsibilities"], 0.5)

    def test_standalone_headings_and_inline_label_content(self):
        jd = """Requirements
Experience: 5 years of fictional analytics work and clear reporting
"""
        resume = "Experience: 5 years of fictional analytics work and clear reporting"
        result = audit(jd, resume)
        # Inline "Experience: ..." remains content instead of starting a new section.
        self.assertEqual(list(result.keys()), ["Requirements"])
        self.assertAlmostEqual(result["Requirements"], 1.0)

    def test_hyphen_and_case_normalization(self):
        jd = """What you will bring
Cross-functional teams and clear written communication skills
"""
        resume = "CROSS-FUNCTIONAL TEAMS AND CLEAR WRITTEN COMMUNICATION SKILLS"
        result = audit(jd, resume)
        self.assertAlmostEqual(result["What you will bring"], 1.0)

    def test_resume_phrase_must_be_contiguous(self):
        jd = """Responsibilities
alpha bravo charlie delta echo foxtrot golf hotel
"""
        # All eight words exist, but not as one contiguous run.
        scrambled = "alpha bravo charlie delta echo foxtrot golf something else hotel"
        result = audit(jd, scrambled)
        self.assertAlmostEqual(result["Responsibilities"], 0.0)

    def test_empty_resume_still_reports_zero(self):
        jd = "Requirements\nalpha bravo charlie delta echo foxtrot golf hotel"
        self.assertEqual(audit(jd, ""), {"Requirements": 0.0})

    def test_non_string_inputs_are_tolerated(self):
        self.assertEqual(audit(None, None), {})
        jd = "Requirements\nalpha bravo charlie delta echo foxtrot golf hotel"
        self.assertEqual(audit(jd, None), {"Requirements": 0.0})

    def test_gpt_reported_stop_titles_after_requirements(self):
        body = "write clear fictional reports and explain simple numbers"
        benefits = (
            "Enjoy pretend snacks and imaginary training budgets for every "
            "fictional employee"
        )
        for heading in (
            "What we offer you",
            "Company",
            "Apply",
            "What is in it for you?",
        ):
            with self.subTest(heading=heading):
                jd = f"Requirements\n{body}\n\n{heading}\n{benefits}\n"
                self.assertEqual(audit(jd, body), {"Requirements": 1.0})

    def test_gpt_reported_body_lines_are_not_stop_headings(self):
        cases = (
            "Privacy and data protection knowledge is required here",
            "Interested in using data to improve business decisions",
        )
        for line in cases:
            with self.subTest(line=line):
                jd = f"Responsibilities\n{line}\n"
                self.assertEqual(audit(jd, line), {"Responsibilities": 1.0})

    def test_tightened_patterns_keep_requirement_sentences_as_content(self):
        cases = (
            "Questions about data quality should be raised with the team",
            "Agency stakeholder management is required for this role",
            "Disclaimer review experience is required for audit reporting",
            "About three years of analytics experience is required",
            "Work at heights certification is required for site visits",
            "Why work with data matters to our fictional team",
        )
        for line in cases:
            with self.subTest(line=line):
                jd = f"Requirements\n{line}\n"
                self.assertEqual(audit(jd, line), {"Requirements": 1.0})

    def test_tightened_stop_headings_still_stop(self):
        body = "write clear fictional reports and explain simple numbers"
        benefits = (
            "Enjoy pretend snacks and imaginary training budgets for every "
            "fictional employee"
        )
        for heading in (
            "What we can offer you",
            "What's in it for you?",
            "Company Overview",
            "Apply now",
            "Interested?",
            "Questions?",
            "Privacy Policy",
            "Privacy Notice",
        ):
            with self.subTest(heading=heading):
                jd = f"Requirements\n{body}\n\n{heading}\n{benefits}\n"
                self.assertEqual(audit(jd, body), {"Requirements": 1.0})

    def test_gpt_reported_body_lines_not_stop_headings_round_two(self):
        cases = (
            (
                "Requirements",
                "Application processing experience is required for this role",
            ),
            (
                "Responsibilities",
                "Work at multiple sites\n"
                "Prepare weekly reports for managers",
            ),
        )
        for heading, body in cases:
            with self.subTest(body=body):
                jd = f"{heading}\n{body}\n"
                self.assertEqual(audit(jd, body), {heading: 1.0})

    def test_company_work_at_heading_still_stops(self):
        body = "write clear fictional reports and explain simple numbers"
        benefits = (
            "Enjoy pretend snacks and imaginary training budgets for every "
            "fictional employee"
        )
        for heading in ("Work at Acme", "Work at Acme Corp", "Work at Our Company"):
            with self.subTest(heading=heading):
                jd = f"Requirements\n{body}\n\n{heading}\n{benefits}\n"
                self.assertEqual(audit(jd, body), {"Requirements": 1.0})

    def test_application_process_heading_still_stops(self):
        body = "write clear fictional reports and explain simple numbers"
        follow = "Send a fictional note to our imaginary recruiter today"
        for heading in ("Application process", "Applications close"):
            with self.subTest(heading=heading):
                jd = f"Requirements\n{body}\n\n{heading}\n{follow}\n"
                self.assertEqual(audit(jd, body), {"Requirements": 1.0})


if __name__ == "__main__":
    unittest.main()
