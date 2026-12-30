"""Coverage of role, location, experience and work rights rules."""

import unittest

import screening


class JobDescriptionEvidence(unittest.TestCase):
    def test_work_rights_are_separate(self):
        line="They have valid rights to work in Australia"
        for identity,extra in [("None",""),("CITIZEN","Australian citizens only.")]:
            a=screening.screen(job(jd=line+"\n"+extra,location="Clayton, VIC (Hybrid)",jd_label="Confirmed"))
            self.assertEqual(a["work_rights_evidence"],[line])
            self.assertEqual(a["identity"],identity)
            self.assertEqual(a["decision"],"Keep")
            self.assertEqual(a["location"]["detail"],"Clayton")

    def test_email_is_not_a_verified_job_description(self):
        for label,body in [("Missing",""),("Excerpt","Australian citizens only. Minimum 5 years required.")]:
            a=screening.screen(job(jd=body,jd_label=label))
            self.assertEqual(a["identity"],"Check")
            self.assertEqual(a["decision"],"Keep")
            self.assertIsNone(a["experience_minimum"])
            self.assertEqual(a["work_rights_evidence"],[])
        self.assertEqual(screening.screen(job(title="Systems Specialist",jd_label="Missing"))["decision"],"Check")


def job(**overrides):
    base = {
        "job_id": "j-1",
        "title": "Data Analyst",
        "jd": "",
        "location": "Melbourne VIC",
        "company": "Acme Analytics Pty Ltd",
        "company_address": "",
    }
    base.update(overrides)
    return base


class ScreeningTests(unittest.TestCase):
    def test_direction_matches_ai_analyst_and_data(self):
        for title in (
            "AI Engineer",
            "Machine Learning Engineer",
            "Business Analyst",
            "Data Analyst",
            "Data Scientist",
            "Analytics Consultant",
        ):
            with self.subTest(title=title):
                self.assertEqual(screening.screen(job(title=title))["decision"], "Keep")

    def test_unrelated_direction_is_skipped(self):
        cases = (
            ("Registered Nurse", "Provide patient care and support."),
            ("Maintenance Planner", "Maintain equipment. Team available across sites."),
            ("Marketing Coordinator", "Plan social campaigns and events."),
        )
        for title, jd in cases:
            with self.subTest(title=title):
                result = screening.screen(job(title=title, jd=jd))
                self.assertEqual(result["decision"], "Skip")
                direction = next(
                    item for item in result["reasons"] if item["rule"] == "direction"
                )
                self.assertFalse(direction["passed"])

    def test_direction_only_in_jd_is_retained_with_note(self):
        result = screening.screen(
            job(title="Operations Coordinator", jd="Analyse data and build reports.")
        )
        self.assertEqual(result["decision"], "Keep")
        direction = next(
            item for item in result["reasons"] if item["rule"] == "direction"
        )
        self.assertIn("description only", direction["detail"])

    def test_experience_boundaries(self):
        cases = (
            ("0-3 years experience", "Keep", 0),
            ("1-3 years of experience", "Keep", 1),
            ("1–3 years of experience", "Keep", 1),
            ("3+ years experience", "Keep", 3),
            ("3-5 years experience", "Keep", 3),
            ("2 years experience", "Keep", 2),
            ("4+ years experience", "Skip", 4),
            ("minimum of 4 years", "Skip", 4),
            ("at least 4 years", "Skip", 4),
            ("5 years experience", "Skip", 5),
            ("4-6 years experience", "Skip", 4),
        )
        for jd, decision, minimum in cases:
            with self.subTest(jd=jd):
                result = screening.screen(job(jd=jd))
                self.assertEqual(result["decision"], decision)
                self.assertEqual(result["experience_minimum"], minimum)

    def test_one_to_three_years_is_retained(self):
        result = screening.screen(job(jd="Requires 1-3 years of experience."))
        self.assertEqual(result["decision"], "Keep")
        self.assertEqual(result["experience_minimum"], 1)

    def test_preferred_experience_is_not_a_hard_filter(self):
        result = screening.screen(job(jd="4 years preferred but not required."))
        self.assertEqual(result["decision"], "Keep")
        self.assertIsNone(result["experience_minimum"])
        self.assertTrue(
            any(
                item["type"] == "preference" and "4 years" in item["detail"]
                for item in result["reasons"]
            )
        )

    def test_entry_level_and_graduate_are_retained(self):
        for title, jd in (
            ("Entry Level Data Analyst", "No experience required."),
            ("Graduate Data Analyst", ""),
        ):
            with self.subTest(title=title):
                result = screening.screen(job(title=title, jd=jd))
                self.assertEqual(result["decision"], "Keep")
                self.assertFalse(result["needs_review"])

    def test_entry_level_with_four_years_is_conflict_and_review(self):
        result = screening.screen(
            job(title="Entry Level Data Analyst", jd="5+ years experience required.")
        )
        self.assertEqual(result["decision"], "Keep")
        self.assertTrue(result["needs_review"])
        experience = next(
            item for item in result["reasons"]
            if item["rule"] == "experience" and "conflict" in item["detail"]
        )
        self.assertIn("5", experience["detail"])

    def test_senior_title_is_preference_only(self):
        result = screening.screen(job(title="Senior Data Analyst"))
        self.assertEqual(result["decision"], "Keep")
        self.assertTrue(
            any(
                item["rule"] == "seniority" and item["type"] == "preference"
                for item in result["reasons"]
            )
        )

    def test_location_boundaries(self):
        hawthorn = screening.screen(job(location="Hawthorn VIC 3122"))
        self.assertEqual(hawthorn["decision"], "Keep")
        self.assertIn("Hawthorn", hawthorn["location"]["detail"])

        sydney = screening.screen(job(location="Sydney NSW"))
        self.assertEqual(sydney["decision"], "Skip")

        remote = screening.screen(job(location="Remote, Australia"))
        self.assertEqual(remote["decision"], "Keep")

        unknown_vic = screening.screen(
            job(location="", company_address="Glen Waverley VIC 3150")
        )
        self.assertEqual(unknown_vic["decision"], "Keep")
        self.assertIn("Location unclear", unknown_vic["location"]["detail"])
        self.assertNotIn("Glen Waverley", unknown_vic["location"]["detail"])

        unknown_nsw = screening.screen(
            job(location="", company_address="Sydney NSW")
        )
        self.assertEqual(unknown_nsw["decision"], "Skip")

        unknown = screening.screen(job(location="", company_address=""))
        self.assertEqual(unknown["decision"], "Skip")

    def test_identity_markers_and_evidence(self):
        cases = (
            ("You must be an Australian citizen to apply.", "CITIZEN"),
            ("Baseline security clearance required.", "CITIZEN"),
            ("PR or citizen accepted.", "PR"),
            ("Full working rights required.", "None"),
            ("PR agency experience required.", "None"),
        )
        for jd, expected in cases:
            with self.subTest(jd=jd):
                result = screening.screen(job(jd=jd))
                self.assertEqual(result["decision"], "Keep")
                self.assertEqual(result["identity"], expected)
                for evidence in result["identity_evidence"]:
                    self.assertGreater(len(evidence), 0)

        citizen = screening.screen(job(jd="You must be an Australian citizen."))
        self.assertTrue(
            any("citizen" in item.casefold() for item in citizen["identity_evidence"])
        )
        clearance = screening.screen(
            job(jd="Baseline security clearance required.")
        )
        self.assertTrue(
            any(
                "clearance" in item.casefold()
                for item in clearance["identity_evidence"]
            )
        )

    def test_identity_does_not_change_decision(self):
        plain = screening.screen(job(title="Data Analyst", jd=""))
        restricted = screening.screen(
            job(title="Data Analyst", jd="Australian citizen only. NV1 clearance required.")
        )
        self.assertEqual(plain["decision"], "Keep")
        self.assertEqual(restricted["decision"], "Keep")
        self.assertEqual(restricted["identity"], "CITIZEN")

    def test_negated_identity_requirements_are_not_markers(self):
        cases = (
            ("No security clearance is required.", "None"),
            ("Security clearance is not required.", "None"),
            ("No citizenship required.", "None"),
            ("Permanent residency is not required.", "None"),
        )
        for jd, expected in cases:
            with self.subTest(jd=jd):
                result = screening.screen(job(jd=jd))
                self.assertEqual(result["decision"], "Keep")
                self.assertEqual(result["identity"], expected)
                self.assertEqual(result["identity_evidence"], [])

    def test_plural_citizens_only_is_citizen(self):
        result = screening.screen(job(jd="Australian citizens only."))
        self.assertEqual(result["decision"], "Keep")
        self.assertEqual(result["identity"], "CITIZEN")
        self.assertTrue(
            any("citizens" in item.casefold() for item in result["identity_evidence"])
        )

    def test_international_is_not_entry_level(self):
        result = screening.screen(
            job(jd="4+ years experience required in international teams.")
        )
        self.assertEqual(result["decision"], "Skip")
        self.assertFalse(result["needs_review"])
        self.assertEqual(result["experience_minimum"], 4)

    def test_internship_is_still_entry_level(self):
        result = screening.screen(job(title="Data Analyst Internship"))
        self.assertEqual(result["decision"], "Keep")

    def test_five_years_preferred_is_retained(self):
        result = screening.screen(job(jd="5 years preferred but not required."))
        self.assertEqual(result["decision"], "Keep")
        self.assertIsNone(result["experience_minimum"])

    def test_service_leave_and_benefits_are_not_experience(self):
        for jd in (
            "Long service leave after 5 years of service.",
            "After 5 years, employees receive long service leave.",
            "4 years of annual leave benefits.",
            "5 years benefits entitlement.",
        ):
            with self.subTest(jd=jd):
                result = screening.screen(job(jd=jd))
                self.assertEqual(result["decision"], "Keep")
                self.assertIsNone(result["experience_minimum"])

        experience = screening.screen(
            job(jd="Minimum 4 years experience, plus great benefits.")
        )
        self.assertEqual(experience["decision"], "Skip")
        self.assertEqual(experience["experience_minimum"], 4)

    def test_english_number_words_in_experience(self):
        cases = (
            ("minimum of four years of experience", "Skip", 4),
            ("at least five years of relevant experience", "Skip", 5),
            ("one year of SQL experience", "Keep", 1),
            ("three years of experience", "Keep", 3),
        )
        for jd, decision, minimum in cases:
            with self.subTest(jd=jd):
                result = screening.screen(job(jd=jd))
                self.assertEqual(result["decision"], decision)
                self.assertEqual(result["experience_minimum"], minimum)

    def test_alternative_experience_requirements_do_not_skip(self):
        for jd in (
            "1 year of SQL experience or 5 years of Python experience.",
            "One year of SQL experience or five years of Python experience.",
            "Either 5 years of Python experience or 1 year of SQL experience.",
        ):
            with self.subTest(jd=jd):
                result = screening.screen(job(jd=jd))
                self.assertEqual(result["decision"], "Keep")
                self.assertEqual(result["experience_minimum"], 1)

    def test_separate_and_clauses_keep_max_and_optional_is_ignored(self):
        and_case = screening.screen(
            job(jd="2 years of SQL experience and 5 years of Python experience required.")
        )
        self.assertEqual(and_case["decision"], "Skip")
        self.assertEqual(and_case["experience_minimum"], 5)

        separate = screening.screen(
            job(jd="2 years of SQL experience required. 5 years of Python experience required.")
        )
        self.assertEqual(separate["decision"], "Skip")
        self.assertEqual(separate["experience_minimum"], 5)

        optional = screening.screen(job(jd="5 years of experience is optional."))
        self.assertEqual(optional["decision"], "Keep")
        self.assertIsNone(optional["experience_minimum"])

    def test_identity_requirement_variants(self):
        cases = (
            ("Applicants must be Australian citizens.", "CITIZEN"),
            ("Australian citizenship is mandatory.", "CITIZEN"),
            ("Australian citizenship required for Government work.", "CITIZEN"),
            ("You must hold Australian citizenship.", "CITIZEN"),
            (
                "No sponsorship is available and you must be an Australian citizen.",
                "CITIZEN",
            ),
            ("Australian Citizens or PR Holders only.", "PR"),
            ("Applicants must be Australian citizens or permanent residents.", "PR"),
            ("We welcome permanent residents and visa holders.", "PR"),
        )
        for jd, expected in cases:
            with self.subTest(jd=jd):
                result = screening.screen(job(jd=jd))
                self.assertEqual(result["decision"], "Keep")
                self.assertEqual(result["identity"], expected)
                self.assertTrue(result["identity_evidence"])

    def test_negation_scope_keeps_positive_identity_requirement(self):
        cases = (
            (
                "No sponsorship is available and you must be an Australian citizen.",
                "CITIZEN",
            ),
            (
                "No sponsorship is available; you must hold Australian citizenship.",
                "CITIZEN",
            ),
            (
                "Australian citizenship is mandatory and no sponsorship is available.",
                "CITIZEN",
            ),
            (
                "No security clearance is required and no citizenship is required.",
                "None",
            ),
            ("Australian citizenship is not mandatory.", "None"),
            (
                "PR agency experience required and Australian citizenship is mandatory.",
                "CITIZEN",
            ),
        )
        for jd, expected in cases:
            with self.subTest(jd=jd):
                result = screening.screen(job(jd=jd))
                self.assertEqual(result["decision"], "Keep")
                self.assertEqual(result["identity"], expected)

    def test_inclusive_welcome_with_visa_holders_is_not_pr(self):
        result = screening.screen(
            job(jd="We welcome applications from permanent residents and visa holders.")
        )
        self.assertEqual(result["decision"], "Keep")
        self.assertEqual(result["identity"], "None")
        self.assertEqual(result["identity_evidence"], [])

    def test_clearance_overrides_pr_in_same_sentence(self):
        result = screening.screen(
            job(
                jd="Must be an Australian citizen or permanent resident and hold a "
                "security clearance."
            )
        )
        self.assertEqual(result["decision"], "Keep")
        self.assertEqual(result["identity"], "CITIZEN")
        self.assertTrue(result["identity_evidence"])

    def test_or_between_skills_does_not_lower_required_years(self):
        result = screening.screen(
            job(jd="4 years of SQL or Python and 1 year of Excel experience.")
        )
        self.assertEqual(result["decision"], "Skip")
        self.assertEqual(result["experience_minimum"], 4)

    def test_company_experience_is_not_applicant_requirement(self):
        result = screening.screen(
            job(jd="We have over 10 years of experience delivering solutions.")
        )
        self.assertEqual(result["decision"], "Keep")
        self.assertIsNone(result["experience_minimum"])

    def test_required_experience_is_not_turned_into_plus_preference(self):
        result = screening.screen(
            job(jd="Experience of at least 1 year required. 5 years is a plus.")
        )
        self.assertEqual(result["decision"], "Keep")
        self.assertEqual(result["experience_minimum"], 1)
        self.assertTrue(
            any(
                item["type"] == "preference" and "5 years" in item["detail"]
                for item in result["reasons"]
            )
        )

    def test_newline_separates_required_from_preferred_experience(self):
        result = screening.screen(
            job(
                jd="6 years of experience required\n"
                "1 year of experience preferred"
            )
        )
        self.assertEqual(result["decision"], "Skip")
        self.assertEqual(result["experience_minimum"], 6)
        self.assertTrue(
            any(
                item["rule"] == "experience"
                and item["type"] == "hard"
                and "6 years" in item["detail"]
                for item in result["reasons"]
            )
        )
        self.assertTrue(
            any(
                item["type"] == "preference" and "1 year" in item["detail"]
                for item in result["reasons"]
            )
        )

    def test_reasons_have_consistent_structure(self):
        result = screening.screen(job(title="Registered Nurse", jd="Patient care."))
        self.assertEqual(result["decision"], "Skip")
        self.assertTrue(result["reasons"])
        for reason in result["reasons"]:
            self.assertEqual(set(reason), {"rule", "type", "passed", "detail"})
            self.assertIn(reason["type"], {"hard", "preference", "info"})
            self.assertIsInstance(reason["passed"], bool)
        self.assertTrue(
            any(
                reason["type"] == "hard" and not reason["passed"]
                for reason in result["reasons"]
            )
        )

    def test_screen_all_keeps_order(self):
        jobs = [job(job_id="a"), job(job_id="b", title="Registered Nurse", jd="")]
        results = screening.screen_all(jobs)
        self.assertEqual([item["job_id"] for item in results], ["a", "b"])
        self.assertEqual([item["decision"] for item in results], ["Keep", "Skip"])

    def test_invalid_input_type(self):
        with self.assertRaises(TypeError):
            screening.screen("not-a-dict")


if __name__ == "__main__":
    unittest.main()
