import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile
import json
import core
import job_fit as fit


JD="Develop Python and SQL pipelines. Experience with Excel and Power BI."
CV="Example Candidate\nBuilt reporting dashboards using Power BI, Python and SQL."


def job(**changes):
    data=dict(title="Data Analyst",company="Fictional Group",location="Melbourne",
              jd=JD,stage="Not applied",jd_label="Confirmed",analysis=dict(identity="None",decision="Keep"))
    return dict(data,**changes)


def output(quote="Develop Python and SQL pipelines.",evidence="Built reporting dashboards using Power BI"):
    result=dict(items=[dict(dimension="Responsibilities",fit="partial",job_quote=quote,resume_quote=evidence,note="Compare project experience.")])
    return dict(choices=[dict(finish_reason="stop",message=dict(content=json.dumps(result)))])


class FitTests(unittest.TestCase):
    def test_corrections_are_reversible(self):
        data=job()
        base=fit.rank([data],CV)[0]["base"]
        row=fit.apply_choices(data,base,{"Excel":"Not required","SQL":"No resume evidence"})
        self.assertEqual(row["score"],67)
        self.assertEqual(row["total"],3)
        self.assertEqual(fit.apply_choices(data,base,{})["score"],75)
        self.assertEqual(data["jd"],JD)

    def test_word_body_and_table(self):
        with TemporaryDirectory() as tmp:
            p=Path(tmp)/"fixture.docx"
            with ZipFile(p,"w") as doc:
                doc.writestr("word/document.xml",f'<w:document xmlns:w="{fit.W[1:-1]}"><w:body>'
                    '<w:p><w:r><w:t>Py</w:t></w:r><w:r><w:t>thon</w:t></w:r></w:p>'
                    '<w:tbl><w:tr><w:tc><w:p><w:r><w:t>Power BI</w:t></w:r></w:p></w:tc></w:tr></w:tbl>'
                    '</w:body></w:document>')
            raw=p.read_bytes()
            self.assertEqual(fit.resume_text(p),"Python\nPower BI")
            self.assertEqual(raw,p.read_bytes())
            p.write_bytes(b"bad")
            with self.assertRaises(ValueError): fit.resume_text(p)

    def test_confirmed_only(self):
        with patch.object(core,"api",side_effect=AssertionError):
            rows=fit.rank([job(),job(jd_label="Pending"),job(jd_label="Missing"),job(stage="Applied")],CV)
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]["score"],75)
        self.assertIn("Excel",fit.report(rows[0]))
        self.assertEqual(rows[0]["priority"],"Review first")

    def test_order_and_exclusions(self):
        skip=job(analysis=dict(identity="None",decision="Skip"))
        jobs=[skip,job(jd="Python."),job(jd="Sell supplies."),job(jd="DAX, ETL, Azure."),job()]
        rows=fit.rank(jobs,CV)
        self.assertEqual([r["level"] for r in rows],[0,2,3,3,4])
        self.assertIsNone(rows[3]["score"])
        for flag in ("PR","CITIZEN","None"):
            j=job(analysis=dict(identity=flag,decision="Keep"))
            self.assertEqual(fit.rank([j],CV)[0]["score"],75)

    def test_redaction(self):
        jd,cv=fit.review_inputs(job(jd=JD+" https://example.org/apply"),CV+" email@example.invalid +00 000 000 000")
        for value in ("https","@","Candidate","000"):
            self.assertNotIn(value,jd+cv)

    def test_exact_quotes_and_failure(self):
        with patch.object(core,"check") as check,patch.object(core,"api",return_value=output()) as api:
            self.assertIn("Compare project",fit.analyse("fake",JD,CV))
            check.assert_called_once()
            self.assertEqual(api.call_count,1)
            for response in [output(evidence="Imaginary skill"),output(quote="Made up role"),{},
                             dict(choices=[dict(finish_reason="length")])]:
                api.return_value=response
                with self.assertRaises(core.ApiError): fit.analyse("fake",JD,CV)

    def test_stop_before_spending(self):
        with patch.object(core,"check",side_effect=core.ApiError("Insufficient funds")),patch.object(core,"api") as api:
            with self.assertRaises(core.ApiError): fit.analyse("fake",JD,CV)
            api.assert_not_called()
