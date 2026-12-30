"""Parse synthetic email bytes in memory without external access."""

import unittest
from email.message import EmailMessage

import mail_import


class AlertCards(unittest.TestCase):
    def test_linkedin_card_boundaries(self):
        for badge in ("13 connections","1 connection","1 school alum","814 school alumni",
                      "1 company alum","5 company alumni","Fast growing","A$80K-A$120K / year"):
            with self.subTest(badge=badge):
                def card(sid,title,employer,location,note):
                    url=f"https://www.linkedin.com/comm/jobs/view/{sid}/"
                    return (f'<a href="{url}?src=logo"><img></a><a href="{url}">{title}</a>'
                            f'<p>{employer} &middot; {location}</p><p>{note}</p>')
                markup=card(1001,"Graduate Analyst","First Group","Glen Waverley, VIC (Hybrid)",badge)
                markup+=card(1002,"Connections Analyst","Second Group","Richmond, VIC","Easy Apply")
                jobs=mail_import.parse_eml(make_email(html=markup),"auto")
                self.assertEqual(len(jobs),2)
                self.assertEqual((jobs[1]["title"],jobs[1]["company"],jobs[1]["location"]),
                                 ("Connections Analyst","Second Group","Richmond, VIC"))
                self.assertTrue(jobs[1]["easy_apply"])
                self.assertFalse(jobs[0]["easy_apply"])
                self.assertNotIn("_linked_title",jobs[1])

    def test_alert_intro_and_plain_badges(self):
        plain=("Hi Candidate,Example is hiring for a Data Analyst role. This is based on your alert.\n"
               "1 school alum\nData Analyst\nExample Group\nMelbourne, VIC\n13 connections\n"
               "Apply with resume & profile\nView job: https://www.linkedin.com/jobs/view/12345/")
        job=mail_import.parse_eml(make_email(plain),"auto")[0]
        self.assertEqual((job["title"],job["company"]),("Data Analyst","Example Group"))

    def test_linkedin_anchor_beats_wrong_plain_title(self):
        url="https://www.linkedin.com/jobs/view/1011/"
        plain="Previous banner\nFirst Group\nMelbourne, VIC (On-site)\n"+url
        markup=f'<a href="{url}">Fast Growing Markets Analyst</a><p>Second Group · Australia (Remote)</p>'
        job=mail_import.parse_eml(make_email(plain,markup),"auto")[0]
        self.assertEqual((job["title"],job["company"],job["location"]),
                         ("Fast Growing Markets Analyst","Second Group","Australia (Remote)"))

    def test_richer_location_wins_in_either_order(self):
        url="https://www.linkedin.com/jobs/view/7654321"
        plain=f"Rewards Analyst\nExample Group\nClayton\n{url}"
        html=(f'<a href="{url}0">Jobs similar to Data Analyst at Example</a>'
              f'<a href="{url}"><img src="cid:logo"></a>'
              f'<a href="{url}">Rewards Analyst</a>'
              '<div>Example Group · Clayton, VIC (Hybrid)</div>')
        for first in ("text", "html"):
            msg=EmailMessage()
            msg.set_content(plain)
            msg.add_alternative(html,subtype="html")
            if first=="html":
                msg.set_payload(list(reversed(msg.get_payload())))
            jobs=mail_import.parse_eml(msg.as_bytes(),"auto")
            self.assertEqual(len(jobs),1)
            self.assertEqual(jobs[0]["title"],"Rewards Analyst")
            self.assertEqual(jobs[0]["company"],"Example Group")
            self.assertEqual(jobs[0]["location"],"Clayton, VIC (Hybrid)")
            self.assertEqual(jobs[0]["jd"],"")
            self.assertEqual(sum(d["code"]=="missing_jd" for d in jobs.diagnostics),1)

    def test_plain_suburb_and_company_with_country(self):
        raw=make_email("Data Analyst\nExample Australia\nClayton\nhttps://www.linkedin.com/jobs/view/123456")
        j=mail_import.parse_eml(raw,"auto")[0]
        self.assertEqual((j["company"],j["location"]),("Example Australia","Clayton"))


def make_email(plain=None, html=None):
    message = EmailMessage()
    message["Subject"] = "Job alert"
    message["From"] = "alerts@example.invalid"
    message["To"] = "candidate@example.invalid"
    message.set_content(plain or "")
    if html is not None:
        message.add_alternative(html, subtype="html")
    return message.as_bytes()


LINKEDIN_PLAIN = """New jobs for you

Data Analyst
Acme Analytics Pty Ltd · Melbourne, VIC
Easy Apply
https://www.linkedin.com/jobs/view/3912345678/?trk=job_alert

Job description:
Build dashboards and reports for the growth team.

Graduate Data Analyst
Beta Corp | Hawthorn VIC
https://www.linkedin.com/jobs/view/3999999999?trk=job_alert
"""

SEEK_HTML = """<html><body>
<div>New jobs for you</div>
<div class="job">
<h2>Data Analyst</h2>
<div>Acme Analytics Pty Ltd</div>
<div>Melbourne VIC 3000</div>
<a href="https://www.seek.com.au/job/87654321?type=standard">Data Analyst</a>
<div>Description:</div>
<div>Analyse customer data and build reports.</div>
<div>Easy Apply</div>
</div>
</body></html>"""

INDEED_PLAIN = """Data Analyst
Acme Analytics Pty Ltd
Melbourne VIC
https://au.indeed.com/viewjob?jk=abc123def456
"""

INDEED_HTML = (
    '<html><body><div><a href="https://au.indeed.com/viewjob?jk=abc123def456">'
    "Data Analyst</a><div>Acme Analytics Pty Ltd</div>"
    "<div>Melbourne VIC</div></div></body></html>"
)

HTML_TWO_JOBS = """<html><body>
<div><a href="https://www.linkedin.com/jobs/view/7001">Data Analyst</a>
<div>Acme Analytics Pty Ltd</div><div>Melbourne VIC</div></div>
<div><a href="https://www.linkedin.com/jobs/view/7002">Graduate Data Analyst</a>
<div>Beta Corp</div><div>Hawthorn VIC</div></div>
</body></html>"""

UNRECOGNIZED = """Check out this role:
https://example.com/careers/apply-now
"""


class MailImportTests(unittest.TestCase):
    def test_linkedin_plain_multiple_jobs(self):
        result = mail_import.parse_eml(make_email(plain=LINKEDIN_PLAIN), "linkedin")
        self.assertIsInstance(result, list)
        self.assertEqual(len(result), 2)
        first = next(item for item in result if item["source_id"] == "3912345678")
        self.assertEqual(first["source"], "linkedin")
        self.assertEqual(first["title"], "Data Analyst")
        self.assertEqual(first["company"], "Acme Analytics Pty Ltd")
        self.assertIn("Melbourne", first["location"])
        self.assertTrue(first["easy_apply"])
        self.assertEqual(first["apply_url"], first["source_url"])
        self.assertIn("Build dashboards", first["jd"])
        second = next(item for item in result if item["source_id"] == "3999999999")
        self.assertEqual(second["title"], "Graduate Data Analyst")
        self.assertEqual(second["company"], "Beta Corp")
        self.assertIn("Hawthorn", second["location"])
        self.assertEqual(second["jd"], "")
        self.assertFalse(second["easy_apply"])
        codes = [item["code"] for item in result.diagnostics]
        self.assertIn("missing_jd", codes)

    def test_seek_html_is_parsed_with_jd_and_easy_apply(self):
        result = mail_import.parse_eml(make_email(html=SEEK_HTML), "seek")
        self.assertEqual(len(result), 1)
        job = result[0]
        self.assertEqual(job["source"], "seek")
        self.assertEqual(job["source_id"], "87654321")
        self.assertEqual(job["title"], "Data Analyst")
        self.assertEqual(job["company"], "Acme Analytics Pty Ltd")
        self.assertIn("Melbourne", job["location"])
        self.assertIn("Analyse customer data", job["jd"])
        self.assertTrue(job["easy_apply"])
        self.assertIn("87654321", job["apply_url"])
        self.assertNotIn("missing_jd", [item["code"] for item in result.diagnostics])

    def test_indeed_duplicate_link_across_mime_parts(self):
        result = mail_import.parse_eml(
            make_email(plain=INDEED_PLAIN, html=INDEED_HTML), "indeed"
        )
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["source_id"], "abc123def456")
        self.assertEqual(result[0]["title"], "Data Analyst")
        self.assertEqual(result[0]["company"], "Acme Analytics Pty Ltd")
        codes = [item["code"] for item in result.diagnostics]
        self.assertIn("duplicate_link", codes)

    def test_html_with_two_jobs(self):
        result = mail_import.parse_eml(make_email(html=HTML_TWO_JOBS), "linkedin")
        self.assertEqual(len(result), 2)
        by_id = {item["source_id"]: item for item in result}
        self.assertEqual(by_id["7001"]["company"], "Acme Analytics Pty Ltd")
        self.assertIn("Melbourne", by_id["7001"]["location"])
        self.assertEqual(by_id["7002"]["company"], "Beta Corp")
        self.assertIn("Hawthorn", by_id["7002"]["location"])

    def test_unrecognized_link_is_reported(self):
        result = mail_import.parse_eml(make_email(plain=UNRECOGNIZED), "linkedin")
        self.assertEqual(len(result), 0)
        codes = [item["code"] for item in result.diagnostics]
        self.assertIn("unrecognized_link", codes)
        self.assertIn("no_jobs", codes)

    def test_empty_email_reports_no_jobs(self):
        result = mail_import.parse_eml(make_email(plain=""), "seek")
        self.assertEqual(len(result), 0)
        self.assertIn("no_jobs", [item["code"] for item in result.diagnostics])

    def test_source_mismatch_is_reported(self):
        result = mail_import.parse_eml(make_email(html=SEEK_HTML), "linkedin")
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["source"], "seek")
        self.assertIn("source_mismatch", [item["code"] for item in result.diagnostics])

    def test_unsupported_source_still_parses_known_links(self):
        result = mail_import.parse_eml(make_email(plain=LINKEDIN_PLAIN), "careerjet")
        self.assertEqual(len(result), 2)
        self.assertIn(
            "unsupported_source", [item["code"] for item in result.diagnostics]
        )

    def test_record_has_all_jph01_fields(self):
        result = mail_import.parse_eml(make_email(html=SEEK_HTML), "seek")
        record = result[0]
        for key in (
            "source", "source_id", "source_url", "apply_url", "company", "title",
            "location", "company_address", "jd", "easy_apply", "employer_job_id",
        ):
            self.assertIn(key, record)

    def test_au_seek_domain_is_supported(self):
        body = (
            "Data Analyst\n"
            "Example\n"
            "Melbourne VIC\n"
            "https://au.seek.com/job/12345678\n"
        )
        result = mail_import.parse_eml(make_email(plain=body), "seek")
        self.assertEqual(len(result), 1)
        record = result[0]
        self.assertEqual(record["source"], "seek")
        self.assertEqual(record["source_id"], "12345678")
        self.assertEqual(record["source_url"], "https://au.seek.com/job/12345678")
        self.assertEqual(record["jd"], "")
        codes = [item["code"] for item in result.diagnostics]
        self.assertIn("missing_jd", codes)
        self.assertNotIn("unrecognized_link", codes)

    def test_seek_domain_requires_boundary(self):
        body = (
            "Data Analyst\n"
            "Example\n"
            "Melbourne VIC\n"
            "https://notseek.com/job/123\n"
            "https://seek.com.au.evil.example/job/456\n"
        )
        result = mail_import.parse_eml(make_email(plain=body), "seek")
        self.assertEqual(len(result), 0)
        codes = [item["code"] for item in result.diagnostics]
        self.assertIn("unrecognized_link", codes)


if __name__ == "__main__":
    unittest.main()
