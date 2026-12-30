import unittest
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from xml.etree import ElementTree as ET

import application_export as exporter
import job_fit
import material_paths

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
W = "{" + W_NS + "}"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"

BASIC_BODY = (
    '<w:p><w:r><w:rPr><w:b/></w:rPr><w:t>Example Candidate</w:t></w:r></w:p>'
    '<w:p>'
    '<w:r><w:rPr><w:b/></w:rPr><w:t xml:space="preserve">Built SQL </w:t></w:r>'
    '<w:r><w:rPr><w:i/></w:rPr><w:t>pipelines with Python</w:t></w:r>'
    '<w:r><w:t xml:space="preserve"> and dashboards.</w:t></w:r>'
    '</w:p>'
    '<w:p><w:r><w:t>Reported findings weekly.</w:t></w:r></w:p>'
)

BASIC_EDITS = [
    {
        "original": "Built SQL pipelines with Python",
        "replacement": "Developed SQL pipelines and Python",
    },
    {
        "original": "and dashboards.",
        "replacement": "and reporting dashboards.",
    },
    {
        "original": "Reported findings weekly.",
        "replacement": "Presented findings weekly.",
    },
]

DEFAULT_COVER = "Experienced analyst ready to contribute."


class MemoryPreferences:
    def __init__(self):
        self.values = {}

    def get(self, name, default=""):
        return self.values.get(name, default)

    def set_value(self, name, value):
        self.values[name] = str(value)
        return True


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


def build_draft(source, edits, cover=DEFAULT_COVER, tailored=None):
    if tailored is None:
        base = job_fit.resume_text(source)
        if any(isinstance(edit, dict) and "original_id" in edit for edit in edits):
            lines = base.splitlines()
            for edit in edits:
                raw_id = str(edit.get("original_id", ""))
                if raw_id.startswith("R") and raw_id[1:].isdigit():
                    index = int(raw_id[1:]) - 1
                    if 0 <= index < len(lines):
                        lines[index] = edit["replacement"]
            tailored = "\n".join(lines)
        else:
            spans = sorted(
                (
                    base.find(edit["original"]),
                    base.find(edit["original"]) + len(edit["original"]),
                    edit["replacement"],
                )
                for edit in edits
            )
            pieces = []
            cursor = 0
            for start, end, replacement in spans:
                pieces.append(base[cursor:start])
                pieces.append(replacement)
                cursor = end
            pieces.append(base[cursor:])
            tailored = "".join(pieces)
    return {
        "items": [],
        "edits": edits,
        "cover_letter": cover,
        "tailored_resume": tailored,
    }


def job_dict(**overrides):
    job = {
        "job_id": "job-test-1",
        "company": "Acme Analytics",
        "title": "Data Analyst",
        "location": "Melbourne VIC",
        "apply_url": "https://jobs.example.test/apply/1001",
        "easy_apply": False,
        "sources": [
            {
                "source": "linkedin",
                "source_id": "1001",
                "source_url": "https://www.linkedin.com/jobs/view/1001",
                "apply_url": "https://jobs.example.test/apply/1001",
                "easy_apply": False,
            }
        ],
    }
    job.update(overrides)
    return job


class ApplicationExportTests(unittest.TestCase):
    def setUp(self):
        self._prefs = MemoryPreferences()
        patcher = patch.object(material_paths, "preferences", self._prefs)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_export_preserves_docx_package_runs_and_applies_multiple_edits(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = make_docx(
                root / "source.docx",
                BASIC_BODY,
                extra_parts={
                    "word/header1.xml": (
                        '<?xml version="1.0" encoding="UTF-8"?>'
                        f'<w:hdr xmlns:w="{W_NS}"><w:p><w:r><w:t>Header stays</w:t>'
                        "</w:r></w:p></w:hdr>"
                    ),
                    "word/footer1.xml": (
                        '<?xml version="1.0" encoding="UTF-8"?>'
                        f'<w:ftr xmlns:w="{W_NS}"><w:p><w:r><w:t>Footer stays</w:t>'
                        "</w:r></w:p></w:ftr>"
                    ),
                    "word/styles.xml": (
                        '<?xml version="1.0" encoding="UTF-8"?>'
                        f'<w:styles xmlns:w="{W_NS}"><w:style w:styleId="Normal">'
                        '<w:name w:val="Normal"/></w:style></w:styles>'
                    ),
                },
            )
            before = source.read_bytes()
            draft = build_draft(source, BASIC_EDITS)
            output_dir = root / "exports"
            folder = exporter.export_application(source, job_dict(), draft, output_dir)

            self.assertEqual(folder.parent, output_dir)
            self.assertTrue(folder.is_dir())
            self.assertEqual(
                sorted(item.name for item in folder.iterdir()),
                ["application.txt", "username_coverletter.docx", "username_resume.docx"],
            )
            self.assertEqual(source.read_bytes(), before)
            self.assertEqual(
                job_fit.resume_text(folder / "username_resume.docx"),
                draft["tailored_resume"],
            )
            self.assertEqual(
                (folder / "application.txt").read_text(encoding="utf-8"),
                "https://jobs.example.test/apply/1001\n",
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

            self.assertIn(b"<w:document", new_xml)
            self.assertIn(b"xmlns:w", new_xml)
            self.assertIn(b"xmlns:r", new_xml)
            document_root = ET.fromstring(new_xml)
            self.assertEqual(len(document_root.findall(".//" + W + "p")), 3)
            self.assertEqual(len(document_root.findall(".//" + W + "b")), 2)
            self.assertEqual(len(document_root.findall(".//" + W + "i")), 1)
            visible = "".join(
                node.text or "" for node in document_root.findall(".//" + W + "t")
            )
            self.assertIn("Developed SQL pipelines and Python", visible)
            self.assertIn("and reporting dashboards.", visible)
            self.assertIn("Presented findings weekly.", visible)
            self.assertNotIn("Built SQL", visible)
            self.assertNotIn("Reported findings", visible)

    def test_export_supports_table_paragraphs_and_xml_special_characters(self):
        body = (
            '<w:p><w:r><w:t>Summary line.</w:t></w:r></w:p>'
            '<w:tbl><w:tr>'
            '<w:tc><w:p><w:r><w:t>Table Skill: SQL and Excel</w:t></w:r></w:p></w:tc>'
            '<w:tc><w:p><w:r><w:t>Other cell stays</w:t></w:r></w:p></w:tc>'
            '</w:tr></w:tbl>'
        )
        edits = [
            {
                "original": "SQL and Excel",
                "replacement": "SQL, Excel, & Power BI <advanced>",
            }
        ]
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = make_docx(root / "table.docx", body)
            draft = build_draft(source, edits)
            folder = exporter.export_application(source, job_dict(), draft, root / "out")
            self.assertEqual(
                job_fit.resume_text(folder / "username_resume.docx"),
                "Summary line.\nTable Skill: SQL, Excel, & Power BI <advanced>\nOther cell stays",
            )
            with zipfile.ZipFile(folder / "username_resume.docx", "r") as archive:
                raw = archive.read("word/document.xml").decode("utf-8")
            self.assertIn("&amp;", raw)
            self.assertIn("&lt;advanced", raw)
            root_xml = ET.fromstring(raw.encode("utf-8"))
            self.assertEqual(len(root_xml.findall(".//" + W + "tbl")), 1)
            self.assertEqual(len(root_xml.findall(".//" + W + "tc")), 2)
            texts = [
                node.text or "" for node in root_xml.findall(".//" + W + "t")
            ]
            self.assertIn("Other cell stays", texts)

    def test_rejects_field_hyperlink_cross_paragraph_ambiguous_and_mismatch(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            basic = make_docx(root / "basic.docx", BASIC_BODY)
            base_text = job_fit.resume_text(basic)
            link = make_docx(
                root / "link.docx",
                '<w:p><w:r><w:t xml:space="preserve">Portfolio: </w:t></w:r>'
                '<w:hyperlink r:id="rId9"><w:r><w:t>example link</w:t></w:r>'
                "</w:hyperlink></w:p>",
            )
            field = make_docx(
                root / "field.docx",
                '<w:p>'
                '<w:r><w:t xml:space="preserve">Name: </w:t></w:r>'
                '<w:r><w:fldChar w:fldCharType="begin"/></w:r>'
                '<w:r><w:instrText xml:space="preserve"> MERGEFIELD name </w:instrText></w:r>'
                '<w:r><w:fldChar w:fldCharType="separate"/></w:r>'
                '<w:r><w:t>Example Name</w:t></w:r>'
                '<w:r><w:fldChar w:fldCharType="end"/></w:r>'
                '</w:p>',
            )
            simple_field = make_docx(
                root / "simple_field.docx",
                '<w:p><w:fldSimple w:instr=" MERGEFIELD x ">'
                '<w:r><w:t>Simple Field</w:t></w:r></w:fldSimple></w:p>',
            )
            repeated = make_docx(
                root / "repeated.docx",
                '<w:p><w:r><w:t>Repeated line.</w:t></w:r></w:p>'
                '<w:p><w:r><w:t>Repeated line.</w:t></w:r></w:p>',
            )
            cases = [
                (
                    basic,
                    {"edits": [], "cover_letter": DEFAULT_COVER, "tailored_resume": base_text},
                    [{"original": "Not in resume", "replacement": "Changed"}],
                ),
                (
                    basic,
                    {"edits": [], "cover_letter": DEFAULT_COVER, "tailored_resume": base_text},
                    [{"original": "Example Candidate\nBuilt SQL", "replacement": "Changed"}],
                ),
                (
                    basic,
                    {"edits": [], "cover_letter": DEFAULT_COVER, "tailored_resume": base_text},
                    [{"original": "Example Candidate Built SQL", "replacement": "Changed"}],
                ),
                (
                    basic,
                    {"edits": [], "cover_letter": DEFAULT_COVER, "tailored_resume": base_text},
                    [
                        {"original": "Built SQL pipelines", "replacement": "One"},
                        {"original": "SQL pipelines with Python", "replacement": "Two"},
                    ],
                ),
                (
                    basic,
                    {"edits": [], "cover_letter": DEFAULT_COVER, "tailored_resume": "Wrong text."},
                    [{"original": "Reported findings weekly.", "replacement": "Presented findings weekly."}],
                ),
                (
                    repeated,
                    {
                        "edits": [],
                        "cover_letter": DEFAULT_COVER,
                        "tailored_resume": job_fit.resume_text(repeated),
                    },
                    [{"original": "Repeated line.", "replacement": "Changed line."}],
                ),
                (
                    link,
                    {
                        "edits": [],
                        "cover_letter": DEFAULT_COVER,
                        "tailored_resume": job_fit.resume_text(link),
                    },
                    [{"original": "example link", "replacement": "updated link"}],
                ),
                (
                    link,
                    {
                        "edits": [],
                        "cover_letter": DEFAULT_COVER,
                        "tailored_resume": job_fit.resume_text(link),
                    },
                    [{"original": "Portfolio: example link", "replacement": "Portfolio updated"}],
                ),
                (
                    field,
                    {
                        "edits": [],
                        "cover_letter": DEFAULT_COVER,
                        "tailored_resume": job_fit.resume_text(field),
                    },
                    [{"original": "Example Name", "replacement": "Changed Name"}],
                ),
                (
                    simple_field,
                    {
                        "edits": [],
                        "cover_letter": DEFAULT_COVER,
                        "tailored_resume": job_fit.resume_text(simple_field),
                    },
                    [{"original": "Simple Field", "replacement": "Changed Field"}],
                ),
            ]
            for index, (source, draft, edits) in enumerate(cases):
                with self.subTest(case=index):
                    candidate = dict(draft)
                    candidate["edits"] = edits
                    output_dir = root / f"rejected-{index}"
                    with self.assertRaises(ValueError):
                        exporter.export_application(
                            source, job_dict(), candidate, output_dir
                        )
                    self.assertFalse(output_dir.exists())

    def test_whitespace_normalization_matches_edit_across_runs_and_tab(self):
        body = (
            "<w:p>"
            '<w:r><w:t xml:space="preserve">Built   SQL</w:t></w:r>'
            '<w:r><w:tab/></w:r>'
            '<w:r><w:t>pipelines with Python</w:t></w:r>'
            '<w:r><w:t xml:space="preserve"> and dashboards.</w:t></w:r>'
            "</w:p>"
        )
        edits = [
            {
                "original": "SQL pipelines",
                "replacement": "SQL pipelines and reports",
            }
        ]
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = make_docx(root / "spaces.docx", body)
            self.assertEqual(
                job_fit.resume_text(source),
                "Built SQL pipelines with Python and dashboards.",
            )
            draft = build_draft(source, edits)
            folder = exporter.export_application(
                source, job_dict(), draft, root / "out"
            )
            self.assertEqual(
                job_fit.resume_text(folder / "username_resume.docx"),
                "Built SQL pipelines and reports with Python and dashboards.",
            )
            with zipfile.ZipFile(folder / "username_resume.docx", "r") as archive:
                raw = archive.read("word/document.xml")
            document_root = ET.fromstring(raw)
            self.assertEqual(len(document_root.findall(".//" + W + "tab")), 0)
            self.assertEqual(len(document_root.findall(".//" + W + "p")), 1)

    def test_duplicate_names_path_safety_and_collision_never_overwrite(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = make_docx(root / "source.docx", BASIC_BODY)
            draft = build_draft(source, BASIC_EDITS)
            output_dir = root / "out"
            output_dir.mkdir()
            unsafe_job = job_dict(
                company='../Acme: <Lab>?*|\\',
                title='Data "Analyst". ',
                job_id=None,
                sources=[],
            )
            first = exporter.export_application(source, unsafe_job, draft, output_dir)
            first_resume = first / "username_resume.docx"
            first_resume.write_text("manual edit", encoding="utf-8")
            second = exporter.export_application(source, unsafe_job, draft, output_dir)
            expected_folder = output_dir / material_paths.folder_name(unsafe_job)
            self.assertEqual(first, expected_folder)
            self.assertEqual(first.resolve().parent, output_dir.resolve())
            self.assertEqual(second, expected_folder)
            self.assertEqual(first_resume.read_text(encoding="utf-8"), "manual edit")
            self.assertFalse(any(ch in first.name for ch in '<>:"/\\|?*'))
            self.assertFalse(first.name.endswith((" ", ".")))
            self.assertTrue(first.is_dir())
            self.assertEqual(
                sorted(item.name for item in first.iterdir()),
                [
                    "application (1).txt",
                    "application.txt",
                    "username_coverletter (1).docx",
                    "username_coverletter.docx",
                    "username_resume (1).docx",
                    "username_resume.docx",
                ],
            )
            self.assertTrue((first / "username_coverletter.docx").is_file())
            self.assertTrue((second / "username_resume (1).docx").is_file())

            collision_job = job_dict(
                company="Acme",
                title="Analyst",
                job_id=None,
                sources=[],
            )
            existing = output_dir / "Acme_Analyst"
            existing.write_text("keep me", encoding="utf-8")
            with self.assertRaises(ValueError):
                exporter.export_application(source, collision_job, draft, output_dir)
            self.assertEqual(existing.read_text(encoding="utf-8"), "keep me")
            self.assertFalse((output_dir / "Acme_Analyst (1)").exists())

            long_job = job_dict(
                company="A" * 250,
                title="B" * 250,
                job_id=None,
                sources=[],
            )
            fourth = exporter.export_application(source, long_job, draft, output_dir)
            self.assertEqual(fourth, output_dir / material_paths.folder_name(long_job))
            self.assertLessEqual(len(fourth.name), 121)
            self.assertTrue(fourth.is_dir())
            self.assertTrue((fourth / "username_resume.docx").is_file())

    def test_cover_letter_is_valid_a4_docx_with_expected_font_and_escaping(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = make_docx(root / "source.docx", BASIC_BODY)
            cover = (
                "Dear Hiring Team,\n\n"
                "I build SQL & Python <dashboards> for stakeholders.\n\n"
                "Regards,\nExample Candidate"
            )
            draft = build_draft(source, BASIC_EDITS, cover=cover)
            folder = exporter.export_application(source, job_dict(), draft, root / "out")
            cover_path = folder / "username_coverletter.docx"
            with zipfile.ZipFile(cover_path, "r") as archive:
                names = archive.namelist()
                for required in (
                    "[Content_Types].xml",
                    "_rels/.rels",
                    "word/document.xml",
                    "word/styles.xml",
                    "word/_rels/document.xml.rels",
                ):
                    self.assertIn(required, names)
                raw = archive.read("word/document.xml")
                styles = archive.read("word/styles.xml").decode("utf-8")
            text = raw.decode("utf-8")
            self.assertIn("SQL &amp; Python &lt;dashboards&gt;", text)
            self.assertNotIn("<dashboards>", text)
            self.assertIn('w:ascii="Times New Roman"', styles)
            self.assertIn('<w:sz w:val="22"/>', styles)

            document_root = ET.fromstring(raw)
            body = document_root.find(W + "body")
            paragraphs = body.findall(W + "p")
            self.assertEqual(len(paragraphs), 4)
            extracted = [
                "".join(node.text or "" for node in paragraph.iter(W + "t"))
                for paragraph in paragraphs
            ]
            self.assertEqual(
                extracted,
                [
                    "Dear Hiring Team,",
                    "I build SQL & Python <dashboards> for stakeholders.",
                    "Regards,",
                    "Example Candidate",
                ],
            )
            page_size = body.find(W + "sectPr").find(W + "pgSz")
            self.assertEqual(page_size.get(W + "w"), "11906")
            self.assertEqual(page_size.get(W + "h"), "16838")

            runs = document_root.findall(".//" + W + "r")
            self.assertTrue(runs)
            for run in runs:
                properties = run.find(W + "rPr")
                self.assertIsNotNone(properties)
                fonts = properties.find(W + "rFonts")
                self.assertIsNotNone(fonts)
                for attr in ("ascii", "hAnsi", "eastAsia", "cs"):
                    self.assertEqual(fonts.get(W + attr), "Times New Roman")
                self.assertEqual(properties.find(W + "sz").get(W + "val"), "22")
                self.assertEqual(properties.find(W + "szCs").get(W + "val"), "22")

    def test_cover_letter_word_count_boundaries_and_invalid_draft(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = make_docx(root / "source.docx", BASIC_BODY)
            valid_edits = [BASIC_EDITS[2]]

            accepted = build_draft(
                source, valid_edits, cover=" ".join(["word"] * 299)
            )
            folder = exporter.export_application(
                source, job_dict(), accepted, root / "accepted"
            )
            with zipfile.ZipFile(folder / "username_coverletter.docx", "r") as archive:
                xml = archive.read("word/document.xml")
            document_root = ET.fromstring(xml)
            extracted = "".join(
                node.text or "" for node in document_root.findall(".//" + W + "t")
            )
            self.assertEqual(len(extracted.split()), 299)

            invalid_covers = [
                " ".join(["word"] * 300),
                "",
                "   \n  ",
                "Dear team,\x00rest",
                None,
            ]
            for index, cover in enumerate(invalid_covers):
                with self.subTest(case=index):
                    draft = build_draft(source, valid_edits, cover=cover)
                    output_dir = root / f"invalid-cover-{index}"
                    with self.assertRaises(ValueError):
                        exporter.export_application(
                            source, job_dict(), draft, output_dir
                        )
                    self.assertFalse(output_dir.exists())

            invalid_drafts = [
                {"edits": "bad", "cover_letter": DEFAULT_COVER, "tailored_resume": "x"},
                {"edits": valid_edits, "cover_letter": DEFAULT_COVER, "tailored_resume": ""},
                {
                    "edits": [{"original": "Reported findings weekly.", "replacement": "x\x00"}],
                    "cover_letter": DEFAULT_COVER,
                    "tailored_resume": "x",
                },
            ]
            for index, draft in enumerate(invalid_drafts):
                with self.subTest(draft=index):
                    output_dir = root / f"invalid-draft-{index}"
                    with self.assertRaises(ValueError):
                        exporter.export_application(
                            source, job_dict(), draft, output_dir
                        )
                    self.assertFalse(output_dir.exists())

    def test_source_validation_and_failure_cleanup(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = make_docx(root / "source.docx", BASIC_BODY)
            draft = build_draft(source, BASIC_EDITS)

            txt_source = root / "resume.txt"
            txt_source.write_text("Plain text resume.", encoding="utf-8")
            with self.assertRaises(ValueError):
                exporter.export_application(
                    txt_source, job_dict(), draft, root / "txt-out"
                )
            self.assertFalse((root / "txt-out").exists())

            bad_docx = root / "bad.docx"
            with zipfile.ZipFile(bad_docx, "w") as archive:
                archive.writestr("word/styles.xml", "<styles/>")
            with self.assertRaises(ValueError):
                exporter.export_application(
                    bad_docx, job_dict(), draft, root / "bad-out"
                )
            self.assertFalse((root / "bad-out").exists())

            existing_output = root / "existing-out"
            existing_output.mkdir()
            original_writer = exporter._write_new_file
            written = []

            def flaky_writer(path, data, created_files):
                original_writer(path, data, created_files)
                written.append(Path(path).name)
                if len(written) == 2:
                    raise RuntimeError("simulated write failure")

            with patch.object(exporter, "_write_new_file", side_effect=flaky_writer):
                with self.assertRaises(RuntimeError):
                    exporter.export_application(
                        source, job_dict(), draft, existing_output
                    )
            self.assertEqual(list(existing_output.iterdir()), [])

            auto_output = root / "auto-out"
            with patch.object(
                exporter, "_write_new_file", side_effect=RuntimeError("simulated failure")
            ):
                with self.assertRaises(RuntimeError):
                    exporter.export_application(
                        source, job_dict(), draft, auto_output
                    )
            self.assertFalse(auto_output.exists())

            open_fail_output = root / "open-fail-out"
            open_fail_folder = open_fail_output / "LinkedIn_901"
            open_fail_folder.mkdir(parents=True)
            existing_file = open_fail_folder / "username_resume.docx"
            existing_file.write_text("keep existing file", encoding="utf-8")
            open_fail_job = job_dict(
                job_id="local-open-fail",
                sources=[{"source": "linkedin", "source_id": "901"}],
            )
            real_open = open

            def failing_open(path, mode="r", *args, **kwargs):
                if Path(path) == existing_file and "x" in mode:
                    raise PermissionError("simulated open failure")
                return real_open(path, mode, *args, **kwargs)

            with patch.object(
                exporter, "_group_has_collision", return_value=False
            ), patch("builtins.open", side_effect=failing_open):
                with self.assertRaises(PermissionError):
                    exporter.export_application(
                        source, open_fail_job, draft, open_fail_output
                    )
            self.assertEqual(
                existing_file.read_text(encoding="utf-8"), "keep existing file"
            )

    def test_rejects_edit_inside_cross_paragraph_field_and_keeps_field_state(self):
        body = (
            "<w:p>"
            '<w:r><w:t xml:space="preserve">Candidate: </w:t></w:r>'
            '<w:r><w:fldChar w:fldCharType="begin"/></w:r>'
            '<w:r><w:instrText xml:space="preserve"> MERGEFIELD fullname </w:instrText></w:r>'
            '<w:r><w:fldChar w:fldCharType="separate"/></w:r>'
            "</w:p>"
            "<w:p>"
            "<w:r><w:t>Example Name</w:t></w:r>"
            '<w:r><w:fldChar w:fldCharType="end"/></w:r>'
            "</w:p>"
            "<w:p><w:r><w:t>Safe trailing line.</w:t></w:r></w:p>"
        )
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = make_docx(root / "cross-field.docx", body)
            self.assertEqual(
                job_fit.resume_text(source),
                "Candidate:\nExample Name\nSafe trailing line.",
            )

            rejected_draft = build_draft(
                source,
                [{"original": "Example Name", "replacement": "Changed Name"}],
            )
            rejected_output = root / "cross-field-rejected"
            with self.assertRaises(ValueError):
                exporter.export_application(
                    source, job_dict(), rejected_draft, rejected_output
                )
            self.assertFalse(rejected_output.exists())

            allowed_draft = build_draft(
                source,
                [
                    {
                        "original": "Safe trailing line.",
                        "replacement": "Edited trailing line.",
                    }
                ],
            )
            folder = exporter.export_application(
                source,
                job_dict(company="Field Co", title="Field Role"),
                allowed_draft,
                root / "cross-field-allowed",
            )
            self.assertEqual(
                job_fit.resume_text(folder / "username_resume.docx"),
                "Candidate:\nExample Name\nEdited trailing line.",
            )
            with zipfile.ZipFile(folder / "username_resume.docx", "r") as archive:
                xml_root = ET.fromstring(archive.read("word/document.xml"))
            field_chars = xml_root.findall(".//" + W + "fldChar")
            self.assertEqual(
                [node.get(W + "fldCharType") for node in field_chars],
                ["begin", "separate", "end"],
            )

    def test_rejects_edit_touching_hidden_run_to_avoid_losing_visible_text(self):
        body = (
            "<w:p>"
            '<w:r><w:rPr><w:vanish/></w:rPr>'
            '<w:t xml:space="preserve">Old </w:t></w:r>'
            '<w:r><w:t>Analyst</w:t></w:r>'
            "</w:p>"
        )
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = make_docx(root / "hidden-mix.docx", body)
            self.assertEqual(job_fit.resume_text(source), "Old Analyst")
            draft = build_draft(
                source,
                [{"original": "Old Analyst", "replacement": "Data Analyst"}],
            )
            output_dir = root / "hidden-mix-out"
            with self.assertRaises(ValueError):
                exporter.export_application(
                    source,
                    job_dict(company="Hidden Co", title="Mix Role"),
                    draft,
                    output_dir,
                )
            self.assertFalse(output_dir.exists())

        hidden_only = (
            "<w:p>"
            '<w:r><w:t xml:space="preserve">Visible </w:t></w:r>'
            '<w:r><w:rPr><w:vanish w:val="1"/></w:rPr>'
            "<w:t>secret</w:t></w:r>"
            '<w:r><w:t xml:space="preserve"> text</w:t></w:r>'
            "</w:p>"
        )
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = make_docx(root / "hidden-only.docx", hidden_only)
            self.assertEqual(job_fit.resume_text(source), "Visible secret text")
            draft = build_draft(
                source,
                [{"original": "secret", "replacement": "private"}],
            )
            output_dir = root / "hidden-only-out"
            with self.assertRaises(ValueError):
                exporter.export_application(
                    source,
                    job_dict(company="Hidden Co", title="Secret Role"),
                    draft,
                    output_dir,
                )
            self.assertFalse(output_dir.exists())

            allowed_draft = build_draft(
                source,
                [{"original": "Visible", "replacement": "Shown"}],
            )
            folder = exporter.export_application(
                source,
                job_dict(company="Hidden Co", title="Visible Role"),
                allowed_draft,
                root / "hidden-allowed",
            )
            self.assertEqual(
                job_fit.resume_text(folder / "username_resume.docx"),
                "Shown secret text",
            )

    def test_rejects_hidden_text_inherited_from_styles_but_allows_visible_style(self):
        styles = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            f'<w:styles xmlns:w="{W_NS}">'
            '<w:style w:type="character" w:styleId="HiddenChar">'
            '<w:rPr><w:vanish/></w:rPr></w:style>'
            '<w:style w:type="character" w:styleId="BaseHidden">'
            '<w:rPr><w:vanish/></w:rPr></w:style>'
            '<w:style w:type="character" w:styleId="ChildHidden">'
            '<w:basedOn w:val="BaseHidden"/></w:style>'
            '<w:style w:type="paragraph" w:styleId="HiddenPara">'
            '<w:rPr><w:vanish/></w:rPr></w:style>'
            '<w:style w:type="character" w:styleId="VisibleChar">'
            '<w:basedOn w:val="CycleA"/><w:rPr><w:b/></w:rPr></w:style>'
            '<w:style w:type="character" w:styleId="CycleA">'
            '<w:basedOn w:val="CycleB"/></w:style>'
            '<w:style w:type="character" w:styleId="CycleB">'
            '<w:basedOn w:val="CycleA"/></w:style>'
            "</w:styles>"
        )
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            rejected_bodies = [
                '<w:p><w:r><w:rPr><w:rStyle w:val="HiddenChar"/></w:rPr>'
                '<w:t xml:space="preserve">Old </w:t></w:r>'
                '<w:r><w:t>Analyst</w:t></w:r></w:p>',
                '<w:p><w:r><w:rPr><w:rStyle w:val="ChildHidden"/></w:rPr>'
                '<w:t xml:space="preserve">Old </w:t></w:r>'
                '<w:r><w:t>Analyst</w:t></w:r></w:p>',
                '<w:p><w:pPr><w:pStyle w:val="HiddenPara"/></w:pPr>'
                '<w:r><w:t xml:space="preserve">Old </w:t></w:r>'
                '<w:r><w:t>Analyst</w:t></w:r></w:p>',
            ]
            for index, body in enumerate(rejected_bodies):
                with self.subTest(case=index):
                    source = make_docx(
                        root / f"styled-{index}.docx",
                        body,
                        extra_parts={"word/styles.xml": styles},
                    )
                    draft = build_draft(
                        source,
                        [{"original": "Old Analyst", "replacement": "Data Analyst"}],
                    )
                    output_dir = root / f"styled-{index}-out"
                    with self.assertRaises(ValueError):
                        exporter.export_application(
                            source, job_dict(), draft, output_dir
                        )
                    self.assertFalse(output_dir.exists())

            visible_body = (
                '<w:p><w:r><w:rPr><w:rStyle w:val="VisibleChar"/></w:rPr>'
                '<w:t xml:space="preserve">Old </w:t></w:r>'
                '<w:r><w:t>Analyst</w:t></w:r></w:p>'
            )
            source = make_docx(
                root / "styled-visible.docx",
                visible_body,
                extra_parts={"word/styles.xml": styles},
            )
            draft = build_draft(
                source,
                [{"original": "Old Analyst", "replacement": "Data Analyst"}],
            )
            folder = exporter.export_application(
                source,
                job_dict(company="Styled Co", title="Visible Role"),
                draft,
                root / "styled-visible-out",
            )
            self.assertEqual(
                job_fit.resume_text(folder / "username_resume.docx"),
                "Data Analyst",
            )

    def test_rejects_docx_exceeding_total_uncompressed_size_limit(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = make_docx(
                root / "large.docx",
                BASIC_BODY,
                extra_parts={"word/padding.bin": "A" * 4096},
            )
            draft = build_draft(source, BASIC_EDITS)
            output_dir = root / "large-out"
            with patch.object(exporter, "_MAX_DOCX_TOTAL_BYTES", 1024):
                with self.assertRaises(ValueError):
                    exporter.export_application(
                        source, job_dict(), draft, output_dir
                    )
            self.assertFalse(output_dir.exists())

    def test_numbered_edit_changes_only_second_duplicate_paragraph(self):
        body = (
            '<w:p><w:r><w:t>Repeated line.</w:t></w:r></w:p>'
            '<w:p><w:r><w:t>Repeated line.</w:t></w:r></w:p>'
            '<w:p><w:r><w:t>Tail line.</w:t></w:r></w:p>'
        )
        edits = [
            {
                "original_id": "R2",
                "original": "Repeated line.",
                "replacement": "Changed second paragraph.",
            }
        ]
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = make_docx(root / "duplicates.docx", body)
            before = source.read_bytes()
            draft = build_draft(source, edits)
            self.assertEqual(
                draft["tailored_resume"],
                "Repeated line.\nChanged second paragraph.\nTail line.",
            )
            folder = exporter.export_application(
                source, job_dict(company="Dup Co", title="Dup Role"), draft, root / "out"
            )
            self.assertEqual(source.read_bytes(), before)
            self.assertEqual(
                job_fit.resume_text(folder / "username_resume.docx"),
                "Repeated line.\nChanged second paragraph.\nTail line.",
            )
            with zipfile.ZipFile(folder / "username_resume.docx", "r") as archive:
                xml_root = ET.fromstring(archive.read("word/document.xml"))
            paragraphs = [
                "".join(node.text or "" for node in paragraph.findall(".//" + W + "t"))
                for paragraph in xml_root.findall(".//" + W + "p")
            ]
            self.assertEqual(
                paragraphs,
                ["Repeated line.", "Changed second paragraph.", "Tail line."],
            )

    def test_numbered_edits_ignore_empty_table_rows_and_local_original_text(self):
        table_body = (
            '<w:p><w:r><w:t>Before table.</w:t></w:r></w:p>'
            "<w:tbl>"
            "<w:tr><w:tc><w:p/></w:tc><w:tc><w:p/></w:tc></w:tr>"
            "<w:tr>"
            '<w:tc><w:p/></w:tc>'
            '<w:tc><w:p><w:r><w:t>Table target.</w:t></w:r></w:p></w:tc>'
            "</w:tr>"
            "</w:tbl>"
            '<w:p><w:r><w:t>After table.</w:t></w:r></w:p>'
        )
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = make_docx(root / "table-empty.docx", table_body)
            edits = [
                {
                    "original_id": "R2",
                    "original": "Table target.",
                    "replacement": "Updated table cell.",
                },
                {
                    "original_id": "R3",
                    "original": "Before table.",
                    "replacement": "Updated trailing line.",
                },
            ]
            draft = build_draft(source, edits)
            self.assertEqual(
                draft["tailored_resume"],
                "Before table.\nUpdated table cell.\nUpdated trailing line.",
            )
            folder = exporter.export_application(
                source,
                job_dict(company="Table Co", title="Table Role"),
                draft,
                root / "out",
            )
            self.assertEqual(
                job_fit.resume_text(folder / "username_resume.docx"),
                "Before table.\nUpdated table cell.\nUpdated trailing line.",
            )

    def test_numbered_edit_ignores_wrong_original_and_uses_id(self):
        body = (
            '<w:p><w:r><w:t>Alpha line.</w:t></w:r></w:p>'
            '<w:p><w:r><w:t>Beta line.</w:t></w:r></w:p>'
        )
        edits = [
            {
                "original_id": "R2",
                "original": "Alpha line.",
                "replacement": "Rewritten beta line.",
            }
        ]
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = make_docx(root / "wrong-original.docx", body)
            draft = build_draft(source, edits)
            self.assertEqual(
                draft["tailored_resume"], "Alpha line.\nRewritten beta line."
            )
            folder = exporter.export_application(
                source,
                job_dict(company="Wrong Co", title="Wrong Original"),
                draft,
                root / "out",
            )
            self.assertEqual(
                job_fit.resume_text(folder / "username_resume.docx"),
                "Alpha line.\nRewritten beta line.",
            )

    def test_rejects_duplicate_out_of_range_and_malformed_numbered_ids(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = make_docx(root / "source.docx", BASIC_BODY)
            base_text = job_fit.resume_text(source)
            invalid_edits = [
                [{"original_id": "R0", "original": "Example Candidate", "replacement": "X"}],
                [{"original_id": "R4", "original": "Reported findings weekly.", "replacement": "X"}],
                [{"original_id": "R", "original": "Example Candidate", "replacement": "X"}],
                [{"original_id": "R01", "original": "Example Candidate", "replacement": "X"}],
                [{"original_id": "r2", "original": "Built SQL pipelines with Python", "replacement": "X"}],
                [{"original_id": "R-1", "original": "Example Candidate", "replacement": "X"}],
                [{"original_id": 2, "original": "Built SQL pipelines with Python", "replacement": "X"}],
                [
                    {"original_id": "R2", "original": "Built SQL pipelines with Python", "replacement": "One"},
                    {"original_id": "R2", "original": "Built SQL pipelines with Python", "replacement": "Two"},
                ],
                [
                    {"original": "Reported findings weekly.", "replacement": "One"},
                    {"original_id": "R2", "original": "Built SQL pipelines with Python", "replacement": "Two"},
                ],
            ]
            for index, edits in enumerate(invalid_edits):
                with self.subTest(case=index):
                    draft = {
                        "edits": edits,
                        "cover_letter": DEFAULT_COVER,
                        "tailored_resume": base_text,
                    }
                    output_dir = root / f"bad-numbered-{index}"
                    with self.assertRaises(ValueError):
                        exporter.export_application(
                            source, job_dict(), draft, output_dir
                        )
                    self.assertFalse(output_dir.exists())

    def test_rejects_numbered_edits_targeting_protected_paragraphs(self):
        protected_bodies = [
            (
                "<w:p>"
                '<w:r><w:t xml:space="preserve">Visible </w:t></w:r>'
                '<w:r><w:rPr><w:vanish/></w:rPr><w:t>secret</w:t></w:r>'
                "</w:p>"
            ),
            (
                '<w:p><w:r><w:t xml:space="preserve">Portfolio: </w:t></w:r>'
                '<w:hyperlink r:id="rId9"><w:r><w:t>example link</w:t></w:r>'
                "</w:hyperlink></w:p>"
            ),
            (
                "<w:p>"
                '<w:r><w:t xml:space="preserve">Name: </w:t></w:r>'
                '<w:r><w:fldChar w:fldCharType="begin"/></w:r>'
                '<w:r><w:instrText xml:space="preserve"> MERGEFIELD name </w:instrText></w:r>'
                '<w:r><w:fldChar w:fldCharType="separate"/></w:r>'
                "<w:r><w:t>Example Name</w:t></w:r>"
                '<w:r><w:fldChar w:fldCharType="end"/></w:r>'
                "</w:p>"
            ),
        ]
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            for index, body in enumerate(protected_bodies):
                with self.subTest(case=index):
                    source = make_docx(root / f"protected-{index}.docx", body)
                    draft = {
                        "edits": [
                            {
                                "original_id": "R1",
                                "original": job_fit.resume_text(source),
                                "replacement": "Changed paragraph.",
                            }
                        ],
                        "cover_letter": DEFAULT_COVER,
                        "tailored_resume": "Changed paragraph.",
                    }
                    output_dir = root / f"protected-{index}-out"
                    with self.assertRaises(ValueError):
                        exporter.export_application(
                            source, job_dict(), draft, output_dir
                        )
                    self.assertFalse(output_dir.exists())

            mixed_body = (
                "<w:p>"
                '<w:r><w:t xml:space="preserve">Visible </w:t></w:r>'
                '<w:r><w:rPr><w:vanish/></w:rPr><w:t>secret</w:t></w:r>'
                "</w:p>"
                '<w:p><w:r><w:t>Safe line.</w:t></w:r></w:p>'
            )
            source = make_docx(root / "protected-mixed.docx", mixed_body)
            allowed_draft = build_draft(
                source,
                [
                    {
                        "original_id": "R2",
                        "original": "Safe line.",
                        "replacement": "Safe edited line.",
                    }
                ],
            )
            folder = exporter.export_application(
                source,
                job_dict(company="Protected Co", title="Safe Role"),
                allowed_draft,
                root / "protected-mixed-out",
            )
            self.assertEqual(
                job_fit.resume_text(folder / "username_resume.docx"),
                "Visible secret\nSafe edited line.",
            )
            with zipfile.ZipFile(folder / "username_resume.docx", "r") as archive:
                xml_root = ET.fromstring(archive.read("word/document.xml"))
            self.assertEqual(len(xml_root.findall(".//" + W + "vanish")), 1)

    def test_material_folder_name_uses_stable_source_priority(self):
        self.assertEqual(
            material_paths.folder_name(
                {
                    "job_id": "local-1",
                    "sources": [{"source": "linkedin", "source_id": 114514}],
                }
            ),
            "LinkedIn_114514",
        )
        self.assertEqual(
            material_paths.folder_name(
                {
                    "job_id": "local-1",
                    "sources": [
                        {"source": "indeed", "source_id": "333"},
                        {"source": "seek", "source_id": "222"},
                        {"source": "LinkedIn", "source_id": "114514"},
                    ],
                }
            ),
            "LinkedIn_114514",
        )
        self.assertEqual(
            material_paths.folder_name(
                {"sources": [{"source": "seek", "source_id": "222"}]}
            ),
            "SEEK_222",
        )
        self.assertEqual(
            material_paths.folder_name(
                {"sources": [{"source": "indeed", "source_id": "333"}]}
            ),
            "Indeed_333",
        )
        self.assertEqual(
            material_paths.folder_name(
                {"job_id": "job-77", "sources": [{"source": "manual"}]}
            ),
            "Local_job-77",
        )
        self.assertEqual(
            material_paths.folder_name({"job_id": "job-77", "sources": []}),
            "Local_job-77",
        )
        self.assertEqual(
            material_paths.folder_name(
                {
                    "job_id": "job-77",
                    "sources": [{"source": "linkedin", "source_id": ""}],
                }
            ),
            "Local_job-77",
        )
        self.assertEqual(
            material_paths.folder_name(
                {"company": "Acme", "title": "Analyst", "sources": []}
            ),
            "Acme_Analyst",
        )
        legacy = material_paths.folder_name(
            {
                "company": "../Acme: <Lab>?",
                "title": 'Data "Analyst". ',
                "sources": [],
            }
        )
        self.assertFalse(any(ch in legacy for ch in '<>:"/\\|?*'))
        self.assertFalse(legacy.endswith((" ", ".")))
        for source_id in ("../evil", "..\\evil", "/abs", "C:\\temp\\x", ".."):
            with self.subTest(source_id=source_id):
                name = material_paths.folder_name(
                    {"sources": [{"source": "linkedin", "source_id": source_id}]}
                )
                self.assertTrue(name)
                self.assertNotIn("/", name)
                self.assertNotIn("\\", name)
                self.assertNotIn(name, (".", ".."))

    def test_export_uses_stable_folder_and_upgrades_whole_group_on_collision(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = make_docx(root / "source.docx", BASIC_BODY)
            draft = build_draft(source, BASIC_EDITS)
            output_dir = root / "out"
            job = job_dict(
                job_id="local-1",
                sources=[{"source": "linkedin", "source_id": 114514}],
            )
            folder = output_dir / "LinkedIn_114514"
            first = exporter.export_application(source, job, draft, output_dir)
            self.assertEqual(first, folder)
            self.assertEqual(
                sorted(item.name for item in first.iterdir()),
                ["application.txt", "username_coverletter.docx", "username_resume.docx"],
            )
            manual_resume = first / "username_resume.docx"
            manual_resume.write_text("manual resume edit", encoding="utf-8")
            second = exporter.export_application(source, job, draft, output_dir)
            self.assertEqual(second, folder)
            self.assertEqual(
                manual_resume.read_text(encoding="utf-8"), "manual resume edit"
            )
            self.assertEqual(
                sorted(item.name for item in folder.iterdir()),
                [
                    "application (1).txt",
                    "application.txt",
                    "username_coverletter (1).docx",
                    "username_coverletter.docx",
                    "username_resume (1).docx",
                    "username_resume.docx",
                ],
            )
            third = exporter.export_application(source, job, draft, output_dir)
            self.assertEqual(third, folder)
            self.assertTrue((folder / "username_resume (2).docx").is_file())
            self.assertEqual(
                (folder / "username_resume (2).docx").read_bytes(),
                (folder / "username_resume (1).docx").read_bytes(),
            )
            conflicting = folder / "username_coverletter (3).docx"
            conflicting.write_text("user cover letter", encoding="utf-8")
            fourth = exporter.export_application(source, job, draft, output_dir)
            self.assertEqual(fourth, folder)
            self.assertEqual(
                conflicting.read_text(encoding="utf-8"), "user cover letter"
            )
            self.assertFalse((folder / "username_resume (3).docx").exists())
            self.assertFalse((folder / "application (3).txt").exists())
            self.assertEqual(
                sorted(item.name for item in folder.iterdir()),
                [
                    "application (1).txt",
                    "application (2).txt",
                    "application (4).txt",
                    "application.txt",
                    "username_coverletter (1).docx",
                    "username_coverletter (2).docx",
                    "username_coverletter (3).docx",
                    "username_coverletter (4).docx",
                    "username_coverletter.docx",
                    "username_resume (1).docx",
                    "username_resume (2).docx",
                    "username_resume (4).docx",
                    "username_resume.docx",
                ],
            )

            fixed_job = job_dict(
                job_id="local-2",
                sources=[{"source": "seek", "source_id": "777"}],
            )
            fixed = output_dir / "SEEK_777"
            fixed.mkdir()
            note = fixed / "notes.txt"
            note.write_text("keep user note", encoding="utf-8")
            reused = exporter.export_application(source, fixed_job, draft, output_dir)
            self.assertEqual(reused, fixed)
            self.assertEqual(note.read_text(encoding="utf-8"), "keep user note")
            self.assertEqual(
                sorted(item.name for item in fixed.iterdir()),
                [
                    "application.txt",
                    "notes.txt",
                    "username_coverletter.docx",
                    "username_resume.docx",
                ],
            )
            rerun = exporter.export_application(source, fixed_job, draft, output_dir)
            self.assertEqual(rerun, fixed)
            self.assertEqual(
                sorted(item.name for item in fixed.iterdir()),
                [
                    "application (1).txt",
                    "application.txt",
                    "notes.txt",
                    "username_coverletter (1).docx",
                    "username_coverletter.docx",
                    "username_resume (1).docx",
                    "username_resume.docx",
                ],
            )

    def test_export_remembers_folders_and_find_folder_uses_memory_or_derived_path(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = make_docx(root / "source.docx", BASIC_BODY)
            draft = build_draft(source, BASIC_EDITS)
            output_a = root / "a"
            output_b = root / "b"
            job = job_dict(
                job_id="local-memory",
                sources=[{"source": "linkedin", "source_id": "114514"}],
            )
            folder_a = exporter.export_application(source, job, draft, output_a)
            self.assertEqual(folder_a, output_a / "LinkedIn_114514")
            self.assertEqual(material_paths.find_folder(job), folder_a)

            self._prefs.set_value("application_output_dir", str(output_b))
            self.assertEqual(material_paths.find_folder(job), folder_a)

            folder_b = exporter.export_application(source, job, draft, output_b)
            self.assertEqual(folder_b, output_b / "LinkedIn_114514")
            self.assertEqual(material_paths.find_folder(job), folder_b)
            self.assertNotEqual(folder_b, folder_a)

            other_job = job_dict(
                job_id="other-local",
                sources=[{"source": "indeed", "source_id": "99"}],
            )
            derived = output_b / "Indeed_99"
            derived.mkdir()
            self.assertEqual(material_paths.find_folder(other_job), derived)

            file_job = job_dict(
                job_id="file-local",
                sources=[{"source": "seek", "source_id": "404"}],
            )
            (output_b / "SEEK_404").write_text("not a directory", encoding="utf-8")
            self.assertIsNone(material_paths.find_folder(file_job))
            self.assertIsNone(
                material_paths.find_folder(
                    job_dict(
                        job_id="missing-local",
                        sources=[{"source": "seek", "source_id": "405"}],
                    )
                )
            )

            self._prefs.values.pop("application_output_dir", None)
            default_dir = root / "Documents" / "Application documents"
            default_dir.mkdir(parents=True)
            default_job = {"job_id": "default-job", "sources": []}
            default_folder = default_dir / "Local_default-job"
            default_folder.mkdir()
            with patch.object(material_paths, "DEFAULT_OUTPUT_DIR", default_dir):
                self.assertEqual(
                    material_paths.find_folder(default_job), default_folder
                )
                self.assertIsNone(
                    material_paths.find_folder(
                        {"job_id": "no-folder", "sources": []}
                    )
                )

    def test_export_succeeds_when_folder_memory_fails(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = make_docx(root / "source.docx", BASIC_BODY)
            draft = build_draft(source, BASIC_EDITS)
            job = job_dict(
                job_id="local-memory-fail",
                sources=[{"source": "linkedin", "source_id": "555"}],
            )
            with patch.object(
                self._prefs, "set_value", side_effect=OSError("read-only")
            ):
                self.assertFalse(
                    material_paths.remember_folder(job, root / "missing")
                )
                folder = exporter.export_application(source, job, draft, root / "out")
            self.assertEqual(folder, root / "out" / "LinkedIn_555")
            self.assertTrue((folder / "username_resume.docx").is_file())

            with patch.object(
                material_paths,
                "remember_folder",
                side_effect=RuntimeError("memory failure"),
            ):
                folder2 = exporter.export_application(
                    source, job, draft, root / "out2"
                )
            self.assertEqual(folder2, root / "out2" / "LinkedIn_555")
            self.assertTrue((folder2 / "username_coverletter.docx").is_file())

    def test_failure_preserves_existing_folder_and_user_files(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = make_docx(root / "source.docx", BASIC_BODY)
            draft = build_draft(source, BASIC_EDITS)
            job = job_dict(
                job_id="local-clean",
                sources=[{"source": "linkedin", "source_id": "556"}],
            )
            output_dir = root / "out"
            base = output_dir / "LinkedIn_556"
            base.mkdir(parents=True)
            note = base / "notes.txt"
            note.write_text("user notes", encoding="utf-8")
            original_writer = exporter._write_new_file
            written = []

            def flaky_writer(path, data, created_files):
                original_writer(path, data, created_files)
                written.append(Path(path).name)
                if len(written) == 2:
                    raise RuntimeError("simulated write failure")

            with patch.object(exporter, "_write_new_file", side_effect=flaky_writer):
                with self.assertRaises(RuntimeError):
                    exporter.export_application(source, job, draft, output_dir)
            self.assertTrue(base.is_dir())
            self.assertEqual(note.read_text(encoding="utf-8"), "user notes")
            self.assertEqual(
                [item.name for item in base.iterdir()], ["notes.txt"]
            )

            edited = base / "username_resume.docx"
            edited.write_text("hand edited resume", encoding="utf-8")
            folder = exporter.export_application(source, job, draft, output_dir)
            self.assertEqual(folder, base)
            self.assertEqual(
                edited.read_text(encoding="utf-8"), "hand edited resume"
            )
            self.assertEqual(note.read_text(encoding="utf-8"), "user notes")
            self.assertFalse((output_dir / "LinkedIn_556 (1)").exists())
            self.assertEqual(
                sorted(item.name for item in folder.iterdir()),
                [
                    "application (1).txt",
                    "notes.txt",
                    "username_coverletter (1).docx",
                    "username_resume (1).docx",
                    "username_resume.docx",
                ],
            )

    def test_export_does_not_follow_symlinked_folders_or_files(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = make_docx(root / "source.docx", BASIC_BODY)
            draft = build_draft(source, BASIC_EDITS)
            output_dir = root / "out"
            output_dir.mkdir()
            outside = root / "outside"
            outside.mkdir()
            target = outside / "target.txt"
            target.write_text("outside data", encoding="utf-8")
            linked_folder = output_dir / "LinkedIn_9001"
            base2 = output_dir / "LinkedIn_9002"
            base2.mkdir()
            linked_file = base2 / "username_resume.docx"
            try:
                linked_folder.symlink_to(outside, target_is_directory=True)
                linked_file.symlink_to(target)
            except (OSError, NotImplementedError):
                self.skipTest("symlinks are not available")
            job1 = job_dict(
                job_id="local-link-1",
                sources=[{"source": "linkedin", "source_id": "9001"}],
            )
            job2 = job_dict(
                job_id="local-link-2",
                sources=[{"source": "linkedin", "source_id": "9002"}],
            )
            with self.assertRaises(ValueError):
                exporter.export_application(source, job1, draft, output_dir)
            self.assertFalse((output_dir / "LinkedIn_9001 (1)").exists())
            folder2 = exporter.export_application(source, job2, draft, output_dir)
            self.assertEqual(folder2, base2)
            self.assertEqual(
                sorted(item.name for item in base2.iterdir()),
                [
                    "application (1).txt",
                    "username_coverletter (1).docx",
                    "username_resume (1).docx",
                    "username_resume.docx",
                ],
            )
            self.assertEqual(
                sorted(item.name for item in outside.iterdir()), ["target.txt"]
            )
            self.assertEqual(target.read_text(encoding="utf-8"), "outside data")
            self.assertTrue(linked_folder.is_symlink())
            self.assertTrue(linked_file.is_symlink())
            self.assertFalse((folder2 / "username_resume (1).docx").is_symlink())


class ApplicationUrlExportTests(unittest.TestCase):
    def setUp(self):
        self._prefs = MemoryPreferences()
        patcher = patch.object(material_paths, "preferences", self._prefs)
        patcher.start()
        self.addCleanup(patcher.stop)
        temp_dir = TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.root = Path(temp_dir.name)
        self.source = make_docx(self.root / "source.docx", BASIC_BODY)
        self.draft = build_draft(self.source, BASIC_EDITS)

    def assert_url_exported(self, cases):
        for index, (label, job, expected_url) in enumerate(cases):
            with self.subTest(case=label):
                folder = exporter.export_application(
                    self.source, job, self.draft, self.root / f"exported-{index}"
                )
                content = (folder / "application.txt").read_text(encoding="utf-8")
                self.assertEqual(content, expected_url + "\n")
                self.assertEqual(content.splitlines(), [expected_url])

    def assert_url_rejected(self, cases, expected_message=None):
        for index, (label, job) in enumerate(cases):
            with self.subTest(case=label):
                output_dir = self.root / f"rejected-{index}"
                with self.assertRaises(ValueError) as caught:
                    exporter.export_application(
                        self.source, job, self.draft, output_dir
                    )
                if expected_message is not None:
                    self.assertIn(expected_message, str(caught.exception))
                self.assertFalse(output_dir.exists())

    def test_application_url_priority_fallback_and_easy_apply(self):
        source_url = "https://jobs.example.test/source"
        source_apply = "https://jobs.example.test/source-apply"
        external_form = "https://external.example.test/form"
        linkedin_url = "https://www.linkedin.com/jobs/view/123456"
        seek_url = "https://www.seek.com.au/job/456"
        plain_source = {"source_url": source_url, "apply_url": source_apply}
        linkedin_source = {
            "source": "linkedin",
            "source_id": "123",
            "source_url": linkedin_url,
            "apply_url": external_form,
            "easy_apply": True,
        }
        seek_source = {
            "source": "seek",
            "source_id": "456",
            "source_url": seek_url,
            "apply_url": seek_url,
            "easy_apply": False,
        }
        easy_job = {"apply_url": external_form, "easy_apply": True}
        cases = [
            (
                "preferred",
                job_dict(
                    apply_url="https://jobs.example.test/preferred",
                    sources=[plain_source],
                ),
                "https://jobs.example.test/preferred",
            ),
            (
                "source_apply",
                job_dict(apply_url="", sources=[plain_source]),
                source_apply,
            ),
            (
                "source_url",
                job_dict(
                    apply_url=None,
                    sources=[
                        {
                            "source_url": "https://jobs.example.test/source-only",
                            "apply_url": "",
                        }
                    ],
                ),
                "https://jobs.example.test/source-only",
            ),
            (
                "easy_apply",
                job_dict(**easy_job, sources=[linkedin_source]),
                linkedin_url,
            ),
            (
                "easy_apply_prefers_easy_source",
                job_dict(**easy_job, sources=[seek_source, linkedin_source]),
                linkedin_url,
            ),
            (
                "http_allowed",
                job_dict(
                    company="Acme",
                    title="Analyst",
                    apply_url="http://jobs.example.test/apply/http",
                ),
                "http://jobs.example.test/apply/http",
            ),
        ]
        self.assert_url_exported(cases)

    def test_rejects_dangerous_or_missing_application_links(self):
        sources = [
            {
                "source_url": "https://jobs.example.test/fallback",
                "apply_url": "https://jobs.example.test/fallback-apply",
            }
        ]
        bad_links = [
            "javascript:alert(1)",
            "data:text/html,<script>alert(1)</script>",
            "file:///C:/secret.txt",
            "ftp://jobs.example.test/job",
            "mailto:user@example.test",
            "https://jobs.example.test/apply\nX-Injected: 1",
            "https://jobs.example.test/apply\r\nX-Injected: 1",
            "https://jobs.example.test/apply with space",
            "//jobs.example.test/apply",
            "https://user:pass@jobs.example.test/apply",
            'https://jobs.example.test/apply"><script>',
        ]
        cases = [
            (link, job_dict(apply_url=link, sources=sources)) for link in bad_links
        ]
        cases.append(
            (
                "missing_application_link",
                job_dict(
                    company="Acme",
                    title="Analyst",
                    apply_url="",
                    sources=[],
                ),
            )
        )
        self.assert_url_rejected(cases)

    def test_easy_apply_rejects_missing_original_post_address(self):
        external_form = "https://external.example.test/form"
        seek_url = "https://www.seek.com.au/job/456"
        linkedin_source = {
            "source": "linkedin",
            "source_id": "123",
            "source_url": "",
            "apply_url": external_form,
            "easy_apply": True,
        }
        seek_source = {
            "source": "seek",
            "source_id": "456",
            "source_url": seek_url,
            "apply_url": seek_url,
            "easy_apply": False,
        }
        easy_job = {"apply_url": external_form, "easy_apply": True}
        cases = [
            (
                "empty_source_url",
                job_dict(**easy_job, sources=[linkedin_source]),
            ),
            ("no_sources", job_dict(**easy_job, sources=[])),
            (
                "missing_source_url_value",
                job_dict(
                    **easy_job,
                    sources=[
                        {
                            **linkedin_source,
                            "source": "seek",
                            "source_id": "456",
                            "source_url": None,
                        }
                    ],
                ),
            ),
            (
                "other_non_easy_source_has_url",
                job_dict(**easy_job, sources=[linkedin_source, seek_source]),
            ),
            (
                "other_non_easy_source_has_url_when_easy_none",
                job_dict(
                    **easy_job,
                    sources=[{**linkedin_source, "source_url": None}, seek_source],
                ),
            ),
        ]
        self.assert_url_rejected(cases, expected_message="posting URL")

    def test_rejects_invalid_hostnames_in_application_url(self):
        invalid_urls = [
            "https://./apply",
            "https://../apply",
            "https://.example.test/apply",
            "https://example.test./apply",
            "https://example..test/apply",
            "https://-bad.example.test/apply",
            "https://bad-.example.test/apply",
            "https://bad_host.example.test/apply",
            "https://999.999.999.999/apply",
        ]
        cases = [(link, job_dict(apply_url=link)) for link in invalid_urls]
        self.assert_url_rejected(cases)

    def test_rejects_invalid_percent_encoding_in_application_url(self):
        invalid_urls = [
            "https://jobs.example.test/%ZZ",
            "https://jobs.example.test/100%",
            "https://jobs.example.test/%A",
            "https://jobs.example.test/apply%0d%0aX-Injected",
            "https://jobs.example.test/%00",
        ]
        self.assert_url_rejected(
            [(link, job_dict(apply_url=link)) for link in invalid_urls]
        )
        valid_urls = [
            "https://jobs.example.test/apply%201001",
            "https://jobs.example.test/%E4%B8%AD",
        ]
        self.assert_url_exported(
            [
                (
                    link,
                    job_dict(
                        company=f"Percent {index}",
                        title="Analyst",
                        apply_url=link,
                    ),
                    link,
                )
                for index, link in enumerate(valid_urls)
            ]
        )

    def test_rejects_unencoded_illegal_url_characters_but_keeps_encoded(self):
        invalid_urls = [
            "https://jobs.example.test/apply|1001",
            "https://jobs.example.test/{job}",
            "https://jobs.example.test/apply/{job}?source=x",
            "https://jobs.example.test/apply[1]",
            "https://jobs.example.test/apply^1",
        ]
        self.assert_url_rejected(
            [(link, job_dict(apply_url=link)) for link in invalid_urls]
        )
        valid_urls = [
            "https://jobs.example.test/apply%7C1001",
            "https://jobs.example.test/%7Bjob%7D",
        ]
        self.assert_url_exported(
            [
                (
                    link,
                    job_dict(
                        company=f"Encoded {index}",
                        title="Analyst",
                        apply_url=link,
                    ),
                    link,
                )
                for index, link in enumerate(valid_urls)
            ]
        )


if __name__ == "__main__":
    unittest.main()
