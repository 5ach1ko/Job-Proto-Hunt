import unittest
from unittest.mock import patch
from candidate_fit import WEIGHTS, education, fields, weighted
from test_job_fit import job, output, JD, CV
import core
import job_fit


class CandidateTests(unittest.TestCase):
    def test_degree_and_major(self):
        jd="Bachelor's degree in Mathematics/IT/Data Science/Computing."
        for major in ["Applied Mathematics","Information Technology","Data Science","Computing and Software Systems"]:
            with self.subTest(major=major):
                self.assertEqual(education(jd,"Bachelor of Science\nMajor: "+major)["value"],1)
        self.assertEqual(education(jd,"Bachelor of Science")["value"],0)
        self.assertEqual(education("Qualifications: Mathematics/IT/Data Science/Computing",
                                   "Bachelor of Design\nMajor: Computing and Software Systems")["value"],1)
        self.assertEqual(education("Degree in Computer Science","Bachelor of Science")["value"],0)
        self.assertEqual(education("MSc in Data Science","MSc in Physics")["value"],0)
        self.assertEqual(education(jd,"Bachelor of Science\nData Science")["value"],1)
        self.assertEqual(education("Degree in Science","BSc")["value"],1)
        self.assertEqual(education("Bachelor of Science in Data Science","BSc")["value"],0)
        self.assertEqual(education("Degree in IT","Bachelor of Science\nIT support experience")["value"],0)
        self.assertEqual(education("PhD in Computing","MSc in Computing")["value"],0)
        self.assertEqual(fields("it was worth it"),[])
        self.assertIsNone(education("No degree required. Master data management.","BSc"))

    def test_related_requires_permission(self):
        cv="Bachelor of Science in Data Science"
        self.assertEqual(education("Degree in Mathematics",cv)["value"],0)
        self.assertEqual(education("Degree in Mathematics or a related field",cv)["value"],.5)

    def test_weights(self):
        self.assertEqual(sum(WEIGHTS.values()),100)
        groups={k:dict(value=1) for k in WEIGHTS}
        groups["Experience & level"]["value"]=0
        self.assertEqual(weighted(groups),(95,100))
        groups["Soft skills"]["value"]=0
        self.assertEqual(weighted(groups),(75,100))
        self.assertEqual(weighted({"Responsibilities":None,"Education":dict(value=.5)}),(50,10))
        self.assertEqual(weighted({}),(None,0))

    def test_soft_corrections(self):
        j=job(jd="Communication, teamwork, leadership.")
        row=job_fit.rank([j],"Explained findings. Leadership.")[0]
        self.assertEqual((row["fit"],row["score"],row["active_weight"]),(60,67,20))
        self.assertIn("Exact soft skill matches 1/3",job_fit.report(row))
        self.assertIn("Related wording",job_fit.report(row))
        fixed=job_fit.apply_choices(j,row["base"],{"Leadership":"No resume evidence"})
        self.assertEqual(fixed["fit"],40)
        self.assertIn("Exact soft skill matches 0/3",job_fit.report(fixed))

    def test_priority_and_identity(self):
        a=job(jd="SQL, Excel, Python. Communication.")
        b=job(jd="SQL, Excel, Python. Leadership.")
        rows=job_fit.rank([a,b],"SQL, Excel, Leadership.")
        self.assertIs(rows[0]["job"],b)
        self.assertEqual([r["fit"] for r in rows],[81,37])
        for tag in ("None","PR","CITIZEN"):
            a["analysis"].update(identity=tag,experience_minimum=3)
            row=job_fit.rank([a],"SQL, Excel. 1 year of experience.")[0]
            self.assertEqual(row["fit"],37)
            self.assertAlmostEqual(row["groups"]["Experience & level"]["value"],1/3)

    def test_negative_and_experience_cap(self):
        j=job(jd="Retail experience not required. Build dashboards. Project delivery.",
              analysis=dict(identity="None",decision="Keep",experience_minimum=2))
        row=job_fit.rank([j],"No experience with dashboards. No project delivery. 5 years of experience.")[0]
        self.assertIsNone(row["groups"]["Industry"])
        self.assertEqual(row["groups"]["Responsibilities"]["value"],0)
        self.assertEqual(row["groups"]["Projects"]["value"],0)
        self.assertEqual(row["groups"]["Experience & level"]["value"],1)

    def test_ai_quoted_review(self):
        row=job_fit.rank([job()],CV)[0]
        with patch.object(core,"check"),patch.object(core,"api",return_value=output()) as api:
            review=job_fit.analyse("fake",JD,CV,row["groups"])
            self.assertIn("AI Revised score 62 ",review)
            self.assertEqual(row["fit"],75)
            api.return_value=output(evidence="")
            with self.assertRaises(core.ApiError):
                job_fit.analyse("fake",JD,CV,row["groups"])
