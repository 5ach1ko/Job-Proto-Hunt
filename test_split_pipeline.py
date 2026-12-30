import json
import unittest
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from xml.etree import ElementTree as ET

import application_export as exporter
import codex_provider
import core
import job_fit
import material_paths
import resume_draft as draft

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
W = "{" + W_NS + "}"

JD = (
    "Acme Analytics is hiring a Data Analyst.\n"
    "Build SQL pipelines and dashboards with Python.\n"
    "Communicate findings to stakeholders."
)
RESUME_TEXT = (
    "Alex Candidate\n"
    "Built SQL pipelines with Python and dashboards.\n"
    "Reported findings weekly."
)
COVER_RULES = "Cover rules secret marker: keep the prototype tone and structure."
COVER_LINE_TWO = "I am applying to Old Target Corp for the [Role] role at [Company Name]."
COVER_TEXT = "\n".join(
    [
        "Dear Hiring Team,",
        COVER_LINE_TWO,
        "At Northstar Analytics I built SQL pipelines with Python and dashboards.",
        "Additional evidence: " + " ".join(["supported"] * 305) + ".",
        "Regards,",
        "Alex Candidate",
    ]
)
COVER_EDITED_LINE_TWO = "I am applying to Acme Analytics for the Data Analyst role."
COVER_TAILORED = COVER_TEXT.replace(COVER_LINE_TWO, COVER_EDITED_LINE_TWO)

RESUME_BODY = (
    '<w:p><w:r><w:rPr><w:b/></w:rPr><w:t>Alex Candidate</w:t></w:r></w:p>'
    '<w:p>'
    '<w:r><w:rPr><w:b/></w:rPr><w:t xml:space="preserve">Built SQL </w:t></w:r>'
    '<w:r><w:rPr><w:i/></w:rPr><w:t>pipelines with Python</w:t></w:r>'
    '<w:r><w:t xml:space="preserve"> and dashboards.</w:t></w:r>'
    '</w:p>'
    '<w:p><w:r><w:t>Reported findings weekly.</w:t></w:r></w:p>'
)

COVER_BODY = (
    '<w:p><w:r><w:t>Dear Hiring Team,</w:t></w:r></w:p>'
    '<w:p>'
    '<w:r><w:rPr><w:b/></w:rPr><w:t xml:space="preserve">I am applying to </w:t></w:r>'
    '<w:r><w:rPr><w:i/></w:rPr><w:t>Old Target Corp</w:t></w:r>'
    '<w:r><w:t xml:space="preserve"> for the [Role] role at [Company Name].</w:t></w:r>'
    '</w:p>'
    '<w:p><w:r><w:t>'
    'At Northstar Analytics I built SQL pipelines with Python and dashboards.'
    '</w:t></w:r></w:p>'
    '<w:p><w:r><w:t>Additional evidence: '
    + " ".join(["supported"] * 305)
    + '.</w:t></w:r></w:p>'
    '<w:p><w:r><w:t>Regards,</w:t></w:r></w:p>'
    '<w:p><w:r><w:t>Alex Candidate</w:t></w:r></w:p>'
)


def make_docx(path, body_xml, extra_parts=None):
    path = Path(path)
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        f'<w:document xmlns:w="{W_NS}" xmlns:r="{R_NS}"><w:body>'
        + body_xml
        + '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/></w:sectPr>'
        "</w:body></w:document>"
    )
    parts = {
        "[Content_Types].xml": (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" '
            'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/></Types>'
        ),
        "_rels/.rels": (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
            'Target="word/document.xml"/></Relationships>'
        ),
        "word/document.xml": document,
    }
    if extra_parts:
        parts.update(extra_parts)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in parts.items():
            archive.writestr(name, data)
    return path


def chat_response(content, finish_reason="stop"):
    return {
        "choices": [
            {"finish_reason": finish_reason, "message": {"content": content}}
        ]
    }


class FakeAsk:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def __call__(self, system, user):
        self.calls.append((system, user))
        if not self.replies:
            raise AssertionError("unexpected model call")
        return self.replies.pop(0)


class MemoryPreferences:
    def __init__(self):
        self.values = {}

    def get(self, name, default=""):
        return self.values.get(name, default)

    def set_value(self, name, value):
        self.values[name] = str(value)
        return True


def job_dict():
    return {
        "job_id": "job-split-1",
        "company": "Acme Analytics",
        "title": "Data Analyst",
        "location": "Melbourne VIC",
        "apply_url": "https://jobs.example.test/apply/42",
        "easy_apply": False,
        "sources": [
            {
                "source": "linkedin",
                "source_id": "42",
                "source_url": "https://www.linkedin.com/jobs/view/42",
                "apply_url": "https://jobs.example.test/apply/42",
                "easy_apply": False,
            }
        ],
    }


class SplitDraftPipelineTests(unittest.TestCase):
    def test_split_requests(self):
        for kind in ("cover", "resume"):
            with TemporaryDirectory() as td:
                rules_path = Path(td) / "rules.txt"
                marker = "cover-letter" if kind == "cover" else "resume-tailoring"
                rules_path.write_text("RULE-" + marker, encoding="utf-8")
                payload = json.dumps({"edits": [{"original_id": "R2", "replacement": "Better wording."}]})
                ask = FakeAsk([payload])
                text = COVER_TEXT if kind == "cover" else RESUME_TEXT
                result = draft.generate(JD, text, rules_path, ask, kind=kind)
                self.assertEqual(len(ask.calls), 1)
                system, user = ask.calls[0]
                self.assertIn(marker, system)
                other = "resume-tailoring" if kind == "cover" else "cover-letter"
                self.assertNotIn(other, system)
                parsed = json.loads(user)
                expected_lines = {f"R{i+1}": line.strip() for i, line in enumerate([l for l in text.splitlines() if l.strip()])}
                self.assertEqual(parsed, {"jd": JD, "resume_lines": expected_lines})
                self.assertIn('RULE-' + marker, system)
                self.assertEqual(result["material_kind"], kind)
                self.assertEqual(result["edits"][0]["original"], expected_lines["R2"])
                self.assertIn("Better wording.", result["tailored_resume"])
                self.assertEqual(result["cover_letter"], "")

    def test_invalid_kind_rejects_without_call(self):
        ask = FakeAsk([])
        with self.assertRaises(ValueError):
            draft.generate(JD, RESUME_TEXT, "rules.txt", ask, kind="invalid")
        self.assertEqual(len(ask.calls), 0)

    def test_deepseek_and_codex_forward_kind_before_work_starts(self):
        with TemporaryDirectory() as tmp:
            rules = Path(tmp) / "rules.txt"
            rules.write_text("rule", encoding="utf-8")
            replies = [
                chat_response(
                    json.dumps(
                        {
                            "edits": [
                                {
                                    "original_id": "R2",
                                    "replacement": COVER_EDITED_LINE_TWO,
                                }
                            ]
                        }
                    )
                ),
            ]
            with patch.object(core, "check") as check, patch.object(
                core, "api", side_effect=replies
            ) as api:
                result = draft.deepseek_generate(
                    "fake-key", JD, COVER_TEXT, rules, kind="cover"
                )
            check.assert_called_once_with("fake-key")
            self.assertEqual(api.call_count, 1)
            self.assertEqual(result["material_kind"], "cover")
            self.assertEqual(result["cover_letter"], "")
            self.assertEqual(result["tailored_resume"], COVER_TAILORED)
            for call in api.call_args_list:
                system = call.args[2]["messages"][0]["content"]
                self.assertTrue(system.startswith("cover-letter\nrule\n"))
                self.assertNotIn("299", system)

            with patch.object(core, "check") as check, patch.object(
                core, "api"
            ) as api:
                with self.assertRaises(ValueError):
                    draft.deepseek_generate(
                        "fake-key", JD, COVER_TEXT, rules, kind="invalid"
                    )
                check.assert_not_called()
                api.assert_not_called()

            sentinel = object()
            with patch.object(
                codex_provider, "_find_codex", return_value="codex.exe"
            ) as find, patch.object(
                codex_provider, "_safe_env", return_value={}
            ), patch.object(
                codex_provider, "_require_chatgpt_login"
            ) as login, patch.object(
                codex_provider, "_make_ask", return_value="ask-fn"
            ), patch.object(
                draft, "generate", return_value=sentinel
            ) as generate:
                codex_result = codex_provider.codex_generate(
                    JD, COVER_TEXT, rules, kind="cover"
                )
            self.assertIs(codex_result, sentinel)
            find.assert_called_once_with()
            login.assert_called_once()
            generate.assert_called_once_with(
                JD, COVER_TEXT, rules, "ask-fn", kind="cover"
            )

            with patch.object(codex_provider, "_find_codex") as find:
                with self.assertRaises(ValueError):
                    codex_provider.codex_generate(
                        JD, COVER_TEXT, rules, kind="invalid"
                    )
                find.assert_not_called()


class SplitExportTests(unittest.TestCase):
    def setUp(self):
        self._prefs = MemoryPreferences()
        patcher = patch.object(material_paths, "preferences", self._prefs)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_resume_split_exports_only_prototype_resume_and_reuses_layout(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = make_docx(
                root / "resume_prototype.docx",
                RESUME_BODY,
                extra_parts={
                    "word/header1.xml": (
                        '<?xml version="1.0" encoding="UTF-8"?>'
                        f'<w:hdr xmlns:w="{W_NS}"><w:p><w:r><w:t>Header stays</w:t>'
                        "</w:r></w:p></w:hdr>"
                    ),
                    "word/styles.xml": (
                        '<?xml version="1.0" encoding="UTF-8"?>'
                        f'<w:styles xmlns:w="{W_NS}"><w:style w:styleId="Normal">'
                        '<w:name w:val="Normal"/></w:style></w:styles>'
                    ),
                },
            )
            self.assertEqual(job_fit.resume_text(source), RESUME_TEXT)
            before = source.read_bytes()
            draft_data = {
                "items": [],
                "edits": [
                    {
                        "original_id": "R2",
                        "replacement": (
                            "Developed SQL pipelines and dashboards in Python."
                        ),
                    },
                    {
                        "original_id": "R3",
                        "replacement": "Presented findings weekly to stakeholders.",
                    },
                ],
                "cover_letter": "",
                "tailored_resume": (
                    "Alex Candidate\n"
                    "Developed SQL pipelines and dashboards in Python.\n"
                    "Presented findings weekly to stakeholders."
                ),
                "material_kind": "resume",
            }
            with patch.object(
                exporter, "_prepare_resume", wraps=exporter._prepare_resume
            ) as prepare, patch.object(
                exporter,
                "_cover_letter_package",
                side_effect=AssertionError("cover package must not be used"),
            ):
                folder = exporter.export_application(
                    source, job_dict(), draft_data, root / "out"
                )
            prepare.assert_called_once_with(source, draft_data)

            self.assertEqual(
                sorted(item.name for item in folder.iterdir()),
                ["application.txt", "username_resume.docx"],
            )
            self.assertEqual(source.read_bytes(), before)
            self.assertEqual(
                job_fit.resume_text(folder / "username_resume.docx"),
                draft_data["tailored_resume"],
            )
            self.assertEqual(
                (folder / "application.txt").read_text(encoding="utf-8"),
                "https://jobs.example.test/apply/42\n",
            )
            with zipfile.ZipFile(source, "r") as original, zipfile.ZipFile(
                folder / "username_resume.docx", "r"
            ) as exported:
                self.assertEqual(original.namelist(), exported.namelist())
                for name in original.namelist():
                    if name == "word/document.xml":
                        self.assertNotEqual(original.read(name), exported.read(name))
                    else:
                        self.assertEqual(original.read(name), exported.read(name))
                new_xml = exported.read("word/document.xml")
            document_root = ET.fromstring(new_xml)
            self.assertEqual(len(document_root.findall(".//" + W + "b")), 2)
            self.assertEqual(len(document_root.findall(".//" + W + "i")), 1)
            visible = "".join(
                node.text or "" for node in document_root.findall(".//" + W + "t")
            )
            self.assertIn("Developed SQL pipelines and dashboards in Python.", visible)
            self.assertIn("Presented findings weekly to stakeholders.", visible)
            self.assertNotIn("Built SQL", visible)

    def test_cover_split_exports_only_prototype_coverletter_without_word_limit(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = make_docx(
                root / "cover_prototype.docx",
                COVER_BODY,
                extra_parts={
                    "word/header1.xml": (
                        '<?xml version="1.0" encoding="UTF-8"?>'
                        f'<w:hdr xmlns:w="{W_NS}"><w:p><w:r><w:t>Cover header stays</w:t>'
                        "</w:r></w:p></w:hdr>"
                    ),
                    "word/styles.xml": (
                        '<?xml version="1.0" encoding="UTF-8"?>'
                        f'<w:styles xmlns:w="{W_NS}"><w:style w:styleId="Normal">'
                        '<w:name w:val="Normal"/></w:style></w:styles>'
                    ),
                },
            )
            self.assertEqual(job_fit.resume_text(source), COVER_TEXT)
            self.assertGreater(len(job_fit.resume_text(source).split()), 299)
            before = source.read_bytes()
            draft_data = {
                "items": [],
                "edits": [
                    {
                        "original_id": "R2",
                        "replacement": COVER_EDITED_LINE_TWO,
                    }
                ],
                "cover_letter": "",
                "tailored_resume": COVER_TAILORED,
                "material_kind": "cover",
            }
            with patch.object(
                exporter, "_prepare_resume", wraps=exporter._prepare_resume
            ) as prepare, patch.object(
                exporter,
                "_cover_letter_paragraphs",
                side_effect=AssertionError("synthetic cover path must not be used"),
            ), patch.object(
                exporter,
                "_cover_letter_package",
                side_effect=AssertionError("synthetic cover path must not be used"),
            ):
                folder = exporter.export_application(
                    source, job_dict(), draft_data, root / "out"
                )
            prepare.assert_called_once_with(source, draft_data)

            self.assertEqual(
                sorted(item.name for item in folder.iterdir()),
                ["application.txt", "username_coverletter.docx"],
            )
            self.assertFalse((folder / "username_resume.docx").exists())
            self.assertEqual(source.read_bytes(), before)
            self.assertEqual(
                job_fit.resume_text(folder / "username_coverletter.docx"),
                draft_data["tailored_resume"],
            )
            self.assertGreater(
                len(job_fit.resume_text(folder / "username_coverletter.docx").split()),
                299,
            )
            with zipfile.ZipFile(source, "r") as original, zipfile.ZipFile(
                folder / "username_coverletter.docx", "r"
            ) as exported:
                self.assertEqual(original.namelist(), exported.namelist())
                for name in original.namelist():
                    if name == "word/document.xml":
                        self.assertNotEqual(original.read(name), exported.read(name))
                    else:
                        self.assertEqual(original.read(name), exported.read(name))
                new_xml = exported.read("word/document.xml")
            document_root = ET.fromstring(new_xml)
            self.assertEqual(len(document_root.findall(".//" + W + "b")), 1)
            self.assertEqual(len(document_root.findall(".//" + W + "i")), 1)
            visible = "".join(
                node.text or "" for node in document_root.findall(".//" + W + "t")
            )
            self.assertIn(COVER_EDITED_LINE_TWO, visible)
            self.assertNotIn("Old Target Corp", visible)

    def test_split_exports_use_numbered_names_and_never_overwrite(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            resume_source = make_docx(root / "resume_prototype.docx", RESUME_BODY)
            cover_source = make_docx(root / "cover_prototype.docx", COVER_BODY)
            resume_draft = {
                "items": [],
                "edits": [
                    {
                        "original_id": "R2",
                        "replacement": (
                            "Developed SQL pipelines and dashboards in Python."
                        ),
                    }
                ],
                "cover_letter": "",
                "tailored_resume": RESUME_TEXT.replace(
                    "Built SQL pipelines with Python and dashboards.",
                    "Developed SQL pipelines and dashboards in Python.",
                ),
                "material_kind": "resume",
            }
            cover_draft = {
                "items": [],
                "edits": [
                    {
                        "original_id": "R2",
                        "replacement": COVER_EDITED_LINE_TWO,
                    }
                ],
                "cover_letter": "",
                "tailored_resume": COVER_TAILORED,
                "material_kind": "cover",
            }
            output_dir = root / "out"
            first = exporter.export_application(
                resume_source, job_dict(), resume_draft, output_dir
            )
            first_resume_bytes = (first / "username_resume.docx").read_bytes()
            first_url = (first / "application.txt").read_text(encoding="utf-8")
            (first / "username_resume.docx").write_bytes(first_resume_bytes)

            second = exporter.export_application(
                resume_source, job_dict(), resume_draft, output_dir
            )
            third = exporter.export_application(
                cover_source, job_dict(), cover_draft, output_dir
            )
            self.assertEqual(first, second)
            self.assertEqual(first, third)
            self.assertEqual(
                (first / "username_resume.docx").read_bytes(), first_resume_bytes
            )
            self.assertEqual(
                (first / "application.txt").read_text(encoding="utf-8"), first_url
            )
            self.assertEqual(
                sorted(item.name for item in first.iterdir()),
                [
                    "application (1).txt",
                    "application (2).txt",
                    "application.txt",
                    "username_coverletter (2).docx",
                    "username_resume (1).docx",
                    "username_resume.docx",
                ],
            )
            self.assertEqual(
                job_fit.resume_text(first / "username_resume (1).docx"),
                resume_draft["tailored_resume"],
            )
            self.assertEqual(
                job_fit.resume_text(first / "username_coverletter (2).docx"),
                cover_draft["tailored_resume"],
            )

            invalid_output = root / "invalid"
            with self.assertRaises(ValueError):
                exporter.export_application(
                    resume_source,
                    job_dict(),
                    dict(resume_draft, material_kind="invalid"),
                    invalid_output,
                )
            self.assertFalse(invalid_output.exists())

    def test_legacy_draft_without_material_kind_still_exports_both_documents(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = make_docx(root / "resume_prototype.docx", RESUME_BODY)
            legacy_draft = {
                "items": [],
                "edits": [
                    {
                        "original_id": "R2",
                        "replacement": (
                            "Developed SQL pipelines and dashboards in Python."
                        ),
                    }
                ],
                "cover_letter": "Experienced analyst ready to contribute.",
                "tailored_resume": RESUME_TEXT.replace(
                    "Built SQL pipelines with Python and dashboards.",
                    "Developed SQL pipelines and dashboards in Python.",
                ),
            }
            folder = exporter.export_application(
                source, job_dict(), legacy_draft, root / "out"
            )
            self.assertEqual(
                sorted(item.name for item in folder.iterdir()),
                [
                    "application.txt",
                    "username_coverletter.docx",
                    "username_resume.docx",
                ],
            )
            self.assertEqual(
                job_fit.resume_text(folder / "username_resume.docx"),
                legacy_draft["tailored_resume"],
            )


if __name__ == "__main__":
    unittest.main()
