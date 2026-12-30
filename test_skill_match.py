"""Fictional text only. No files, services or application state needed."""

import unittest

from skill_match import match_skills


def names(rows):
    return [row["name"] for row in rows]


class SkillMatchTests(unittest.TestCase):
    def test_numeric_experience_and_products(self):
        for text in ("SQL experience: 0 years.", "SQL Server experience: 0.00 years.",
                     "I have never used MS SQL Server.", "I have 0.0 years of SQL experience.",
                     "MS SQL Server is not required.", "Never used MS Excel or MS SQL Server."):
            with self.subTest(text=text):
                self.assertEqual(match_skills("SQL", text)["score"],0)
        for text in ("I have 2.0 years of SQL experience.", "I have 0.5 years of SQL experience.",
                     "SQL experience: 0.25 years.", "10 years using Microsoft SQL Server."):
            with self.subTest(text=text):
                self.assertEqual(match_skills("SQL", text)["score"],100)
        self.assertEqual(match_skills("SQL Server experience is not required. Python required.", "Python")["score"],100)
        self.assertEqual(match_skills("0–3 years of SQL experience", "SQL")["score"],100)
        self.assertIsNone(match_skills("Excel in a fast-paced team", "Excel")["score"])

    def test_aliases_and_order(self):
        jd = "PowerBI, SQL, Power BI, pandas, ML, Tableau, machine learning, R."
        resume = "Used Pandas and power-bi. Built machine-learning models."
        result = match_skills(jd, resume)
        self.assertEqual(result["score"], 50)
        self.assertEqual(names(result["matched"]), ["Power BI", "pandas", "machine learning"])
        self.assertEqual(names(result["missing"]), ["SQL", "Tableau", "R"])
        for row in result["missing"]:
            self.assertEqual(row["resume"], "")

    def test_vocabulary(self):
        skills = [
            "Python", "SQL", "R", "Power BI", "Tableau", "Excel", "Power Query",
            "DAX", "ETL", "AWS", "Azure", "machine learning", "pandas",
            "statistics", "data visualisation", "stakeholder management", "communication",
        ]
        resume = (
            "PYTHON3, Structured Query Language, r, PowerBI, tableau, MS Excel, "
            "PowerQuery, Data Analysis Expressions, Extract, Transform and Load, "
            "Amazon Web Services, Microsoft Azure, ML, Pandas, statistical analysis, "
            "data visualization, managing stakeholders and communication skills."
        )
        result = match_skills("\n".join(skills), resume)
        self.assertEqual(names(result["matched"]), skills)
        self.assertEqual(result["score"], 100)
        self.assertEqual(result["missing"], [])

    def test_empty_and_zero(self):
        empty = dict(score=None, matched=[], missing=[])
        for jd in ("", "  ", "Australian citizen, PR, visa and work rights required."):
            self.assertEqual(match_skills(jd, "Python"), empty)
        self.assertEqual(match_skills("SQL.", "\t \n"), dict(
            score=None, matched=[], missing=[dict(name="SQL", jd="SQL.", resume="")]))
        self.assertEqual(match_skills("SQL", "Python")["score"], 0)

    def test_boundaries_and_identity(self):
        noise = "R&D, R & D, R and D, PowerPoint, NoSQL, JavaScript, excellent, SQLish."
        self.assertIsNone(match_skills(noise, noise)["score"])
        jd = "No visa sponsorship. SQL and R required. Citizens only."
        result = match_skills(jd, noise + " Work rights, PR and SQL.")
        self.assertEqual(result["score"], 50)
        self.assertEqual(names(result["missing"]), ["R"])

    def test_negative_requirements(self):
        for text in (
            "No prior experience with Python or SQL required.",
            "Python and SQL skills are not mandatory.",
            "We don't require Python, SQL or Azure.",
            "Experience in Python isn't necessary.",
            "No knowledge of SQL needed.",
        ):
            with self.subTest(text=text):
                result = match_skills(text + " Excel preferred.", "Excel")
                self.assertEqual(names(result["matched"]), ["Excel"])
                self.assertEqual(result["missing"], [])

    def test_negative_resume_and_later_evidence(self):
        resume = (
            "I have no experience in SQL or Python, but used Excel. "
            "Never worked with Azure. I lack Tableau skills. "
            "Developed  Python scripts! More details."
        )
        result = match_skills("SQL, Python, Excel, Azure, Tableau.", resume)
        self.assertEqual(result["score"], 40)
        self.assertEqual(names(result["missing"]), ["SQL", "Azure", "Tableau"])
        self.assertEqual(result["matched"][0]["resume"], "Developed  Python scripts!")

    def test_mixed_clauses(self):
        jd = "SQL is required, Python is not required. Not only R but also DAX."
        result = match_skills(jd, "SQL and DAX, but no experience with R.")
        self.assertEqual(names(result["matched"]), ["SQL", "DAX"])
        self.assertEqual(names(result["missing"]), ["R"])
        self.assertEqual(result["score"], 67)

    def test_gpt_reported_negation_regressions(self):
        jd = "We do not require candidates to know SQL. Python required."
        result = match_skills(jd, "Python")
        self.assertEqual(result["score"], 100)
        self.assertEqual(names(result["matched"]), ["Python"])
        self.assertEqual(result["missing"], [])

        for resume in (
            "I have never written SQL.",
            "I have no experience whatsoever with SQL.",
        ):
            with self.subTest(resume=resume):
                result = match_skills("SQL", resume)
                self.assertEqual(result["score"], 0)
                self.assertEqual(result["matched"], [])
                self.assertEqual(names(result["missing"]), ["SQL"])

        result = match_skills("Python", "I do not have experience programming in Python.")
        self.assertEqual(result["score"], 0)
        self.assertEqual(names(result["missing"]), ["Python"])

        result = match_skills(
            "No visa sponsorship. Python required.",
            "I do not require sponsorship and have never written code in Java, "
            "but I do have experience programming in Python.",
        )
        self.assertEqual(result["score"], 100)
        self.assertEqual(names(result["matched"]), ["Python"])

    def test_round_to_even(self):
        jd = "Python, R, SQL, Excel, Tableau, Azure, DAX, AWS"
        self.assertEqual(match_skills(jd, "Python")["score"], 12)

    def test_gpt_reported_negation_regressions_round_two(self):
        jd = "We do not require any experience at all with SQL. Python required."
        result = match_skills(jd, "Python")
        self.assertEqual(result["score"], 100)
        self.assertEqual(names(result["matched"]), ["Python"])
        self.assertEqual(result["missing"], [])

        for resume in (
            "I have zero years of SQL experience.",
            "I have no experience at all with SQL.",
            "I have never used Microsoft SQL Server.",
        ):
            with self.subTest(resume=resume):
                result = match_skills("SQL", resume)
                self.assertEqual(result["score"], 0)
                self.assertEqual(result["matched"], [])
                self.assertEqual(names(result["missing"]), ["SQL"])
                self.assertEqual(result["missing"][0]["jd"], "SQL")
                self.assertEqual(result["missing"][0]["resume"], "")

        result = match_skills("SQL", "I have never used Microsoft SQL Server. I write SQL daily.")
        self.assertEqual(result["score"], 100)
        self.assertEqual(names(result["matched"]), ["SQL"])
        self.assertEqual(result["matched"][0]["resume"], "I write SQL daily.")

    def test_long_verbatim_evidence(self):
        jd = "SQL " + "x" * 500 + " Power   BI " + "y" * 500 + " DAX."
        resume = "Dax " + "z" * 500 + " PowerBI " + "w" * 500 + " sql."
        result = match_skills(jd, resume)
        self.assertEqual(result["score"], 100)
        for row in result["matched"]:
            for key, source in (("jd", jd), ("resume", resume)):
                quote = row[key]
                self.assertIn(quote, source)
                self.assertLessEqual(len(quote), 240)
                self.assertIn(row["name"].lower().replace(" ", ""),
                              quote.lower().replace(" ", ""))

    def test_gpt_reported_negation_regressions_round_three(self):
        jd = "We do not require you to know SQL. Python required."
        result = match_skills(jd, "Python")
        self.assertEqual(result["score"], 100)
        self.assertEqual(names(result["matched"]), ["Python"])
        self.assertEqual(result["missing"], [])

        for resume in (
            "SQL experience: none.",
            "I have 0 years of SQL experience.",
            "I have never used Excel or Microsoft SQL Server.",
            "I have no experience with Python or with SQL.",
        ):
            with self.subTest(resume=resume):
                result = match_skills("SQL", resume)
                self.assertEqual(result["score"], 0)
                self.assertEqual(result["matched"], [])
                self.assertEqual(names(result["missing"]), ["SQL"])
                self.assertEqual(result["missing"][0]["jd"], "SQL")
                self.assertEqual(result["missing"][0]["resume"], "")

        result = match_skills("SQL", "I have 10 years of SQL experience.")
        self.assertEqual(result["score"], 100)
        self.assertEqual(names(result["matched"]), ["SQL"])
        self.assertEqual(result["matched"][0]["resume"],
                         "I have 10 years of SQL experience.")


if __name__ == "__main__":
    unittest.main()
