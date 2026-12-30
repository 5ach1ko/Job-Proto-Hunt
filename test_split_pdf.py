import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import application_export as exporter
import material_paths
from application_ui import ApplicationWindow
from test_split_pipeline import (
    COVER_BODY,
    COVER_EDITED_LINE_TWO,
    COVER_TAILORED,
    RESUME_BODY,
    RESUME_TEXT,
    MemoryPreferences,
    job_dict,
    make_docx,
)


def resume_draft():
    return {
        "items": [],
        "edits": [
            {
                "original_id": "R2",
                "replacement": "Developed SQL pipelines and dashboards in Python.",
            }
        ],
        "cover_letter": "",
        "tailored_resume": RESUME_TEXT.replace(
            "Built SQL pipelines with Python and dashboards.",
            "Developed SQL pipelines and dashboards in Python.",
        ),
        "material_kind": "resume",
    }


def cover_draft():
    return {
        "items": [],
        "edits": [{"original_id": "R2", "replacement": COVER_EDITED_LINE_TWO}],
        "cover_letter": "",
        "tailored_resume": COVER_TAILORED,
        "material_kind": "cover",
    }


class SplitPdfSourceTests(unittest.TestCase):
    def test_repeated_exports_report_latest_numbered_docx_to_pdf(self):
        with TemporaryDirectory() as tmp, patch.object(
            material_paths, "preferences", MemoryPreferences()
        ):
            root = Path(tmp)
            resume_source = make_docx(root / "resume_prototype.docx", RESUME_BODY)
            cover_source = make_docx(root / "cover_prototype.docx", COVER_BODY)
            output_dir = root / "out"
            exports = [
                ("resume", resume_source, resume_draft(), "username_resume.docx", "application.txt"),
                (
                    "cover",
                    cover_source,
                    cover_draft(),
                    "username_coverletter (1).docx",
                    "application (1).txt",
                ),
                (
                    "resume",
                    resume_source,
                    resume_draft(),
                    "username_resume (2).docx",
                    "application (2).txt",
                ),
                (
                    "cover",
                    cover_source,
                    cover_draft(),
                    "username_coverletter (3).docx",
                    "application (3).txt",
                ),
            ]
            folder = None
            for kind, source, draft, expected_doc, expected_url in exports:
                written = []
                result = exporter.export_application(
                    source, job_dict(), draft, output_dir, written_files=written
                )
                if folder is None:
                    folder = result
                self.assertEqual(result, folder)
                expected_files = [folder / expected_doc, folder / expected_url]
                self.assertEqual([Path(path) for path in written], expected_files)
                for path in expected_files:
                    self.assertTrue(path.is_file())

                window = ApplicationWindow.__new__(ApplicationWindow)
                window.export_path = result
                window.written_files = [Path(path) for path in written]
                window.kind = kind
                self.assertEqual(window._pdf_source_files(), [folder / expected_doc])


if __name__ == "__main__":
    unittest.main()
