"""Offline tests for pdf_export using fictional temporary files and mocked subprocesses."""
import contextlib
import itertools
import json
import os
import re
import struct
import subprocess
import tempfile
import unittest
import zipfile
import zlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pdf_export


VALID_PDF = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n"
CONTENT_TYPES_XML = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="xml" ContentType="application/xml"/>'
    '<Override PartName="/word/document.xml" '
    'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
    "</Types>"
)
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def _document_xml(text="Fictional sample resume text for testing."):
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:body><w:p><w:r><w:t>"
        + text
        + "</w:t></w:r></w:p></w:body></w:document>"
    )


def make_docx(path, text="Fictional sample resume text for testing."):
    path = Path(path)
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("[Content_Types].xml", CONTENT_TYPES_XML)
        archive.writestr("word/document.xml", _document_xml(text))
    return path


def make_corrupt_deflate_docx(path, text="Fictional sample resume text for testing."):
    path = Path(path)
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", CONTENT_TYPES_XML)
        archive.writestr("word/document.xml", _document_xml(text))
    with zipfile.ZipFile(path) as archive:
        compressed_size = archive.getinfo("word/document.xml").compress_size
    data = bytearray(path.read_bytes())
    name_bytes = b"word/document.xml"
    name_pos = data.find(name_bytes)
    header_pos = data.rfind(b"PK\x03\x04", 0, name_pos) if name_pos >= 0 else -1
    if header_pos < 0 or compressed_size < 3:
        raise AssertionError("unable to build corrupt deflate fixture")
    name_len = int.from_bytes(data[header_pos + 26:header_pos + 28], "little")
    extra_len = int.from_bytes(data[header_pos + 28:header_pos + 30], "little")
    data_start = header_pos + 30 + name_len + extra_len
    for offset in range(data_start + 2, data_start + compressed_size):
        data[offset] = 0xFF
    path.write_bytes(bytes(data))
    return path


def _png_chunk(kind, data, crc=None):
    if crc is None:
        crc = zlib.crc32(kind + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", crc)


def _png_ihdr(width, height, bit_depth=8, color_type=2, interlace=0):
    return struct.pack(
        ">IIBBBBB", width, height, bit_depth, color_type, 0, 0, interlace
    )


def _png_raw(width, height, channels=3):
    return (b"\x00" + b"\x00" * (width * channels)) * height


def make_png(width=800, height=1100):
    ihdr = _png_ihdr(width, height)
    return (
        PNG_SIGNATURE
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", zlib.compress(_png_raw(width, height)))
        + _png_chunk(b"IEND", b"")
    )


def make_png_from_raw(width, height, raw, bit_depth=8, color_type=2, interlace=0):
    return (
        PNG_SIGNATURE
        + _png_chunk(
            b"IHDR", _png_ihdr(width, height, bit_depth, color_type, interlace)
        )
        + _png_chunk(b"IDAT", zlib.compress(bytes(raw)))
        + _png_chunk(b"IEND", b"")
    )


def make_indexed_png(width=8, height=8, bit_depth=8, include_plte=True):
    ihdr = _png_ihdr(width, height, bit_depth=bit_depth, color_type=3)
    row_bytes = (width * bit_depth + 7) // 8
    raw = (b"\x00" + b"\x00" * row_bytes) * height
    chunks = PNG_SIGNATURE + _png_chunk(b"IHDR", ihdr)
    if include_plte:
        chunks += _png_chunk(b"PLTE", bytes([0, 1, 2, 3, 4, 5]))
    chunks += _png_chunk(b"IDAT", zlib.compress(raw))
    chunks += _png_chunk(b"IEND", b"")
    return chunks


ADAM7_PASSES = (
    (0, 0, 8, 8),
    (4, 0, 8, 8),
    (0, 4, 4, 8),
    (2, 0, 4, 4),
    (0, 2, 2, 4),
    (1, 0, 2, 2),
    (0, 1, 1, 2),
)


def make_interlaced_png(width, height, invalid_filter=False):
    parts = []
    marked = False
    for x0, y0, dx, dy in ADAM7_PASSES:
        if width <= x0 or height <= y0:
            continue
        pass_width = (width - x0 + dx - 1) // dx
        pass_height = (height - y0 + dy - 1) // dy
        if pass_width <= 0 or pass_height <= 0:
            continue
        row_bytes = (pass_width * 3 * 8 + 7) // 8
        stride = row_bytes + 1
        part = bytearray(stride * pass_height)
        if invalid_filter and not marked:
            row = 1 if pass_height > 1 else 0
            part[row * stride] = 5
            marked = True
        parts.append(part)
    raw = b"".join(bytes(part) for part in parts)
    return make_png_from_raw(width, height, raw, interlace=1)


def make_png_header_only(width=800, height=1100):
    """The 33-byte header+IHDR-only file reported as an invalid success sample."""
    return PNG_SIGNATURE + _png_chunk(b"IHDR", _png_ihdr(width, height))


class WorkDirManager:
    def __init__(self, root, counter):
        self.root = Path(root)
        self.counter = counter
        self.created = []

    def make(self, prefix=None, dir=None, **kwargs):
        directory = self.root / f"work_{next(self.counter)}"
        directory.mkdir()
        self.created.append(directory)
        return str(directory)


class PdfExportTests(unittest.TestCase):
    def setUp(self):
        self._session = tempfile.TemporaryDirectory()
        self.addCleanup(self._session.cleanup)
        self.root = Path(self._session.name)
        self._counter = itertools.count(1)

    def make_source(self, name="Jane_resume.docx", directory=None, text=None):
        target_dir = Path(directory) if directory is not None else self.root
        target_dir.mkdir(parents=True, exist_ok=True)
        path = target_dir / name
        if text is None:
            make_docx(path)
        else:
            make_docx(path, text)
        return path

    def new_case_dir(self):
        directory = self.root / f"case_{next(self._counter)}"
        directory.mkdir()
        return directory

    def run_convert(
        self,
        source,
        output_dir=None,
        pages=2,
        words=120,
        pdf_bytes=VALID_PDF,
        stdout=None,
        returncode=0,
        stderr="",
        write_pdf=True,
        timeout=False,
        os_error=False,
        powershell="powershell.exe",
    ):
        manager = WorkDirManager(self.root, self._counter)
        calls = []

        def fake_run(command, **kwargs):
            script_text = ""
            try:
                index = list(command).index("-File")
                script_path = Path(command[index + 1])
                if script_path.is_file():
                    script_text = script_path.read_text(encoding="ascii")
            except (ValueError, IndexError, OSError):
                script_text = ""
            calls.append({"command": list(command), "kwargs": dict(kwargs), "script": script_text})
            if timeout:
                raise subprocess.TimeoutExpired(command, kwargs.get("timeout", 1))
            if os_error:
                raise OSError("fictional launch failure")
            env = kwargs.get("env") or {}
            pdf_path = env.get("JPH_PDF_PATH")
            if write_pdf and pdf_path:
                Path(pdf_path).write_bytes(pdf_bytes)
            output = stdout if stdout is not None else json.dumps({"pages": pages, "words": words})
            return SimpleNamespace(returncode=returncode, stdout=output, stderr=stderr)

        patches = [
            patch("pdf_export._find_powershell", return_value=powershell),
            patch("pdf_export.tempfile.mkdtemp", side_effect=manager.make),
            patch("pdf_export.subprocess.run", side_effect=fake_run),
        ]
        result = None
        error = None
        with contextlib.ExitStack() as stack:
            for item in patches:
                stack.enter_context(item)
            try:
                result = pdf_export.convert_docx(source, output_dir)
            except BaseException as exc:  # keep test failure details visible
                error = exc
        return result, error, calls, manager

    def run_render(
        self,
        pdf_path,
        page,
        png_bytes=None,
        returncode=0,
        stderr="",
        stdout="",
        write_png=True,
        multiple=False,
        timeout=False,
    ):
        manager = WorkDirManager(self.root, self._counter)
        calls = []

        def fake_run(command, **kwargs):
            command_list = list(command)
            calls.append({"command": command_list, "kwargs": dict(kwargs)})
            if timeout:
                raise subprocess.TimeoutExpired(command_list, kwargs.get("timeout", 1))
            if write_png:
                prefix = Path(command_list[-1])
                page_arg = command_list[command_list.index("-f") + 1]
                content = make_png() if png_bytes is None else png_bytes
                (Path(str(prefix) + f"-{page_arg}.png")).write_bytes(content)
                if multiple:
                    (Path(str(prefix) + "-extra.png")).write_bytes(make_png())
            return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)

        patches = [
            patch("pdf_export._find_pdftoppm", return_value="pdftoppm.exe"),
            patch("pdf_export.tempfile.mkdtemp", side_effect=manager.make),
            patch("pdf_export.subprocess.run", side_effect=fake_run),
        ]
        result = None
        error = None
        with contextlib.ExitStack() as stack:
            for item in patches:
                stack.enter_context(item)
            try:
                result = pdf_export.render_page(pdf_path, page)
            except BaseException as exc:
                error = exc
        return result, error, calls, manager

    def assert_cleaned(self, manager):
        for directory in manager.created:
            self.assertFalse(directory.exists(), f"temporary directory leaked: {directory}")

    def make_pdf(self, name="sample.pdf", directory=None, content=VALID_PDF):
        target_dir = Path(directory) if directory is not None else self.root
        target_dir.mkdir(parents=True, exist_ok=True)
        path = target_dir / name
        path.write_bytes(content)
        return path

    def make_runtime_package(self, parent, dirname, create_exe=True):
        package_dir = Path(parent) / dirname
        exe = package_dir.joinpath(
            "dependencies", "native", "poppler", "Library", "bin", "pdftoppm.exe"
        )
        if create_exe:
            exe.parent.mkdir(parents=True, exist_ok=True)
            exe.write_bytes(b"fictional pdftoppm binary")
        else:
            package_dir.mkdir(parents=True, exist_ok=True)
        return package_dir, exe

    # ---------------------------------------------------------------- convert_docx

    def test_convert_docx_success_same_directory_and_fixed_script(self):
        source = self.make_source("Jane_resume.docx")
        original_bytes = source.read_bytes()
        original_mtime = source.stat().st_mtime_ns

        result, error, calls, manager = self.run_convert(source, pages=2, words=150)

        self.assertIsNone(error)
        self.assertEqual(set(result), {"path", "pages", "words", "warnings"})
        self.assertIsInstance(result["path"], Path)
        self.assertTrue(result["path"].is_absolute())
        self.assertEqual(result["path"], (source.parent / "Jane_resume.pdf").resolve())
        self.assertTrue(result["path"].is_file())
        self.assertEqual(result["path"].read_bytes(), VALID_PDF)
        self.assertEqual(result["pages"], 2)
        self.assertEqual(result["words"], 150)
        self.assertEqual(result["warnings"], [])
        self.assertEqual(source.read_bytes(), original_bytes)
        self.assertEqual(source.stat().st_mtime_ns, original_mtime)
        self.assert_cleaned(manager)

        self.assertEqual(len(calls), 1)
        call = calls[0]
        command = call["command"]
        kwargs = call["kwargs"]
        self.assertIs(kwargs.get("shell"), False)
        self.assertTrue(kwargs.get("timeout", 0) > 0)
        self.assertEqual(kwargs.get("timeout"), pdf_export.WORD_TIMEOUT_SECONDS)
        self.assertEqual(kwargs.get("creationflags"), getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.assertIn("-NoProfile", command)
        self.assertIn("-NonInteractive", command)
        self.assertIn("-File", command)

        env = kwargs["env"]
        self.assertEqual(env["JPH_DOCX_PATH"], str(source.resolve()))
        self.assertEqual(Path(env["JPH_PDF_PATH"]).name, "export.pdf")
        self.assertEqual(Path(env["JPH_PDF_PATH"]).parent, manager.created[0])

        # User input must not be interpolated into the script or command line.
        self.assertNotIn(str(source.resolve()), command)
        self.assertNotIn(source.name, command)
        script = call["script"]
        self.assertEqual(script, pdf_export._WORD_SCRIPT)
        self.assertNotIn(source.name, script)
        self.assertNotIn(str(source), script)

        # Fixed script contract: hidden independent instance, read-only open,
        # no recent files, no link updates, macros disabled, prompts off,
        # statistics, export, and finally cleanup.
        required = [
            "New-Object -ComObject Word.Application",
            "$word.Visible = $false",
            "$word.DisplayAlerts = 0",
            "$word.AutomationSecurity = 3",
            "UpdateLinksAtOpen = $false",
            "ConfirmConversions = $false",
            "$word.Documents.Open($docxPath, $false, $true, $false)",
            "ComputeStatistics(2)",
            "ComputeStatistics(0)",
            "ExportAsFixedFormat($pdfPath, 17)",
            "finally",
            "$doc.Close($false)",
            "$word.Quit($false)",
            "FinalReleaseComObject",
        ]
        for fragment in required:
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, script)

    def test_source_special_characters_are_passed_only_through_environment(self):
        name = "resume; $x 'fictional' (test).docx"
        source = self.make_source(name)
        result, error, calls, manager = self.run_convert(source)

        self.assertIsNone(error)
        self.assertEqual(result["path"].name, "resume; $x 'fictional' (test).pdf")
        call = calls[0]
        self.assertNotIn(str(source), call["command"])
        self.assertNotIn(name, call["script"])
        self.assertEqual(call["kwargs"]["env"]["JPH_DOCX_PATH"], str(source.resolve()))
        self.assert_cleaned(manager)

    def test_convert_docx_output_dir_and_collision_numbering(self):
        source = self.make_source("Jane_resume.docx")
        out_dir = self.root / "exports"
        out_dir.mkdir()
        existing = out_dir / "Jane_resume.pdf"
        existing.write_bytes(b"%PDF-existing-placeholder")

        first, error, _calls, manager = self.run_convert(source, output_dir=out_dir)
        self.assertIsNone(error)
        self.assertEqual(first["path"], (out_dir / "Jane_resume_2.pdf").resolve())
        self.assertEqual(existing.read_bytes(), b"%PDF-existing-placeholder")
        self.assertEqual(first["path"].read_bytes(), VALID_PDF)
        self.assert_cleaned(manager)

        second, error, _calls, manager = self.run_convert(source, output_dir=out_dir)
        self.assertIsNone(error)
        self.assertEqual(second["path"], (out_dir / "Jane_resume_3.pdf").resolve())
        self.assertEqual(existing.read_bytes(), b"%PDF-existing-placeholder")
        self.assert_cleaned(manager)

        # Default output stays next to the source and also respects collisions.
        (source.parent / "Jane_resume.pdf").write_bytes(b"other")
        third, error, _calls, manager = self.run_convert(source)
        self.assertIsNone(error)
        self.assertEqual(third["path"], (source.parent / "Jane_resume_2.pdf").resolve())
        self.assertEqual((source.parent / "Jane_resume.pdf").read_bytes(), b"other")
        self.assert_cleaned(manager)

    def test_convert_docx_rejects_invalid_sources_without_launching_subprocess(self):
        missing = self.root / "missing.docx"
        wrong_suffix = self.root / "notes.txt"
        wrong_suffix.write_text("fictional text", encoding="utf-8")
        not_zip = self.root / "bad.docx"
        not_zip.write_bytes(b"not a zip archive")
        empty_zip_doc = self.root / "empty_doc.docx"
        with zipfile.ZipFile(empty_zip_doc, "w") as archive:
            archive.writestr("[Content_Types].xml", CONTENT_TYPES_XML)
            archive.writestr("word/document.xml", b"   ")
        missing_parts = self.root / "missing_part.docx"
        with zipfile.ZipFile(missing_parts, "w") as archive:
            archive.writestr("[Content_Types].xml", CONTENT_TYPES_XML)
        malformed_xml = self.root / "malformed.docx"
        with zipfile.ZipFile(malformed_xml, "w") as archive:
            archive.writestr("[Content_Types].xml", CONTENT_TYPES_XML)
            archive.writestr("word/document.xml", "<w:document><unclosed>")
        folder = self.root / "folder.docx"
        folder.mkdir()
        word_temp = self.make_source("~$resume.docx")
        unc_path = r"\\server\share\resume.docx"

        cases = [
            ("none", None),
            ("missing", missing),
            ("wrong_suffix", wrong_suffix),
            ("not_zip", not_zip),
            ("empty_doc", empty_zip_doc),
            ("missing_parts", missing_parts),
            ("malformed_xml", malformed_xml),
            ("folder", folder),
            ("word_temp", word_temp),
            ("unc", unc_path),
        ]
        for label, candidate in cases:
            with self.subTest(case=label):
                with patch("pdf_export.subprocess.run") as run_mock, patch(
                    "pdf_export._find_powershell", return_value="powershell.exe"
                ):
                    with self.assertRaises(ValueError):
                        pdf_export.convert_docx(candidate)
                    run_mock.assert_not_called()

    def test_convert_docx_rejects_corrupt_content_types_and_invalid_document_xml(self):
        wrong_ns_document = _document_xml().replace(
            "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
            "urn:not-wordprocessingml",
        )
        cases = [
            (
                "repro_corrupt_content_types_and_other_body",
                '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><unclosed>',
                "<other/>",
            ),
            (
                "malformed_content_types",
                '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">',
                _document_xml(),
            ),
            ("non_xml_content_types", "not xml at all", _document_xml()),
            (
                "wrong_content_types_namespace",
                '<Types xmlns="urn:not-content-types"/>',
                _document_xml(),
            ),
            (
                "wrong_content_types_root",
                '<Other xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>',
                _document_xml(),
            ),
            (
                "empty_content_types_root",
                '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>',
                _document_xml(),
            ),
            (
                "content_types_missing_document_declaration",
                '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                '<Default Extension="xml" ContentType="application/xml"/>'
                "</Types>",
                _document_xml(),
            ),
            (
                "content_types_wrong_document_content_type",
                CONTENT_TYPES_XML.replace(
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml",
                    "application/xml",
                ),
                _document_xml(),
            ),
            ("other_document_root", CONTENT_TYPES_XML, "<other/>"),
            (
                "missing_document_body",
                CONTENT_TYPES_XML,
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:p/></w:document>',
            ),
            (
                "empty_document_body",
                CONTENT_TYPES_XML,
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body/></w:document>',
            ),
            (
                "invalid_body_child",
                CONTENT_TYPES_XML,
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><other/></w:body></w:document>',
            ),
            (
                "unknown_body_child_alongside_paragraph",
                CONTENT_TYPES_XML,
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                "<w:body><w:p><w:r><w:t>fictional</w:t></w:r></w:p><w:bogus/></w:body>"
                "</w:document>",
            ),
            (
                "duplicate_document_body",
                CONTENT_TYPES_XML,
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                "<w:body><w:p><w:r><w:t>fictional</w:t></w:r></w:p></w:body>"
                "<w:body><w:p><w:r><w:t>duplicate</w:t></w:r></w:p></w:body>"
                "</w:document>",
            ),
            ("wrong_document_namespace", CONTENT_TYPES_XML, wrong_ns_document),
            ("non_xml_document", CONTENT_TYPES_XML, "<w:document><unclosed>"),
        ]
        for label, content_types, document in cases:
            with self.subTest(case=label):
                case_dir = self.new_case_dir()
                candidate = case_dir / f"{label}.docx"
                with zipfile.ZipFile(candidate, "w") as archive:
                    archive.writestr("[Content_Types].xml", content_types)
                    archive.writestr("word/document.xml", document)
                with patch("pdf_export.subprocess.run") as run_mock, patch(
                    "pdf_export._find_powershell", return_value="powershell.exe"
                ):
                    with self.assertRaises(ValueError):
                        pdf_export.convert_docx(candidate)
                    run_mock.assert_not_called()
                self.assertEqual(list(case_dir.glob("*.pdf")), [])

    def test_convert_docx_rejects_unknown_xml_encoding_with_safe_chinese_error(self):
        encoding_name = "FICTIONAL-ENCODING-XYZ"
        declaration = f'<?xml version="1.0" encoding="{encoding_name}"?>'
        cases = [
            (
                "content_types",
                declaration + CONTENT_TYPES_XML.split("?>", 1)[1],
                _document_xml(),
            ),
            (
                "document",
                CONTENT_TYPES_XML,
                declaration + _document_xml().split("?>", 1)[1],
            ),
        ]
        for label, content_types, document in cases:
            with self.subTest(case=label):
                case_dir = self.new_case_dir()
                candidate = case_dir / f"{label}.docx"
                with zipfile.ZipFile(candidate, "w") as archive:
                    archive.writestr("[Content_Types].xml", content_types)
                    archive.writestr("word/document.xml", document)
                with patch("pdf_export.subprocess.run") as run_mock, patch(
                    "pdf_export._find_powershell", return_value="powershell.exe"
                ):
                    with self.assertRaises(ValueError) as context:
                        pdf_export.convert_docx(candidate)
                    run_mock.assert_not_called()
                message = str(context.exception)
                self.assertRegex(message, r"[A-Za-z]{3,}")
                self.assertNotIn(encoding_name, message)
                self.assertNotIn("encoding", message.lower())
                self.assertNotIn("codec", message.lower())
                self.assertEqual(list(case_dir.glob("*.pdf")), [])

    def test_convert_docx_rejects_corrupt_deflate_with_safe_chinese_error(self):
        case_dir = self.new_case_dir()
        source = make_corrupt_deflate_docx(case_dir / "corrupt_deflate.docx")
        with patch("pdf_export.subprocess.run") as run_mock, patch(
            "pdf_export._find_powershell", return_value="powershell.exe"
        ):
            with self.assertRaises(ValueError) as context:
                pdf_export.convert_docx(source)
            run_mock.assert_not_called()
        message = str(context.exception)
        self.assertRegex(message, r"[A-Za-z]{3,}")
        self.assertNotIn("zlib", message.lower())
        self.assertNotIn("deflate", message.lower())
        self.assertNotIn("error", message.lower())
        self.assertEqual(list(case_dir.glob("*.pdf")), [])

    def test_convert_docx_accepts_valid_content_types_and_body_markup(self):
        case_dir = self.new_case_dir()
        source = case_dir / "Jane_resume.docx"
        document = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            "<w:body>"
            '<w:bookmarkStart w:id="1" w:name="fictional"/>'
            "<w:p><w:r><w:t>Fictional sample.</w:t></w:r></w:p>"
            '<w:bookmarkEnd w:id="1"/>'
            "<w:sectPr/>"
            "</w:body></w:document>"
        )
        with zipfile.ZipFile(source, "w") as archive:
            archive.writestr("[Content_Types].xml", CONTENT_TYPES_XML)
            archive.writestr("word/document.xml", document)
        result, error, _calls, manager = self.run_convert(source)
        self.assertIsNone(error)
        self.assertTrue(result["path"].is_file())
        self.assert_cleaned(manager)

    def test_convert_docx_rejects_invalid_output_dir_without_launching_subprocess(self):
        source = self.make_source("Jane_resume.docx")
        file_target = self.root / "not_dir.txt"
        file_target.write_text("fictional", encoding="utf-8")
        cases = [
            ("file", file_target),
            ("missing_dir", self.root / "no_such_dir"),
            ("unc", r"\\server\share\out"),
        ]
        for label, output_dir in cases:
            with self.subTest(case=label):
                with patch("pdf_export.subprocess.run") as run_mock, patch(
                    "pdf_export._find_powershell", return_value="powershell.exe"
                ):
                    with self.assertRaises(ValueError):
                        pdf_export.convert_docx(source, output_dir=output_dir)
                    run_mock.assert_not_called()

    def test_convert_docx_rejects_invalid_or_missing_pdf_and_cleans_temp(self):
        cases = [
            ("missing_file", False, b""),
            ("bad_header", True, b"NOTPDF\n%%EOF\n"),
            ("missing_eof", True, b"%PDF-1.4\nincomplete body\n"),
            ("too_short", True, b"%PDF"),
        ]
        for label, write_pdf, payload in cases:
            with self.subTest(case=label):
                case_dir = self.new_case_dir()
                source = self.make_source("Jane_resume.docx", directory=case_dir)
                result, error, calls, manager = self.run_convert(
                    source,
                    write_pdf=write_pdf,
                    pdf_bytes=payload,
                )
                self.assertIsNone(result)
                self.assertIsInstance(error, pdf_export.PdfExportError)
                self.assertEqual(list(case_dir.glob("*.pdf")), [])
                self.assertEqual(len(calls), 1)
                self.assert_cleaned(manager)

    def test_convert_docx_rejects_pdf_with_trailing_content_after_eof(self):
        trailing_cases = [
            (
                "incomplete_object_after_eof",
                VALID_PDF + b"1 0 obj\n<< /Type /Catalog >>\nendobj\n",
            ),
            ("partial_trailer_after_eof", VALID_PDF + b"trailer\n<< /Size 2"),
            ("garbage_after_eof", VALID_PDF + b"garbage"),
        ]
        for label, payload in trailing_cases:
            with self.subTest(case=label):
                case_dir = self.new_case_dir()
                source = self.make_source("Jane_resume.docx", directory=case_dir)
                result, error, _calls, manager = self.run_convert(
                    source, pdf_bytes=payload
                )
                self.assertIsNone(result)
                self.assertIsInstance(error, pdf_export.PdfExportError)
                self.assertRegex(str(error), r"[A-Za-z]{3,}")
                self.assertEqual(list(case_dir.glob("*.pdf")), [])
                self.assert_cleaned(manager)

        # Trailing whitespace after the final %%EOF is still accepted.
        case_dir = self.new_case_dir()
        source = self.make_source("Jane_resume.docx", directory=case_dir)
        payload = VALID_PDF + b"\r\n \t\n"
        result, error, _calls, manager = self.run_convert(source, pdf_bytes=payload)
        self.assertIsNone(error)
        self.assertEqual(result["path"].read_bytes(), payload)
        self.assert_cleaned(manager)

    def test_convert_docx_failures_are_chinese_safe_and_clean_temp(self):
        secret = "CONFIDENTIAL_FICTIONAL_BODY_TOKEN_12345"
        scenarios = [
            ("nonzero", {"returncode": 1, "stderr": secret, "stdout": secret}),
            ("timeout", {"timeout": True}),
            ("os_error", {"os_error": True}),
            ("bad_json", {"stdout": "not json " + secret}),
            ("zero_pages", {"pages": 0, "words": 10}),
            ("negative_words", {"pages": 1, "words": -1}),
            ("bool_pages", {"stdout": json.dumps({"pages": True, "words": 10})}),
            ("missing_keys", {"stdout": json.dumps({"pages": 1})}),
        ]
        for label, options in scenarios:
            with self.subTest(case=label):
                case_dir = self.new_case_dir()
                source = self.make_source("Jane_resume.docx", directory=case_dir, text=secret)
                result, error, _calls, manager = self.run_convert(source, **options)
                self.assertIsNone(result)
                self.assertIsInstance(error, pdf_export.PdfExportError)
                message = str(error)
                self.assertRegex(message, r"[A-Za-z]{3,}")
                self.assertNotIn(secret, message)
                self.assertNotIn(source.name, message)
                self.assertNotIn("Token", message)
                self.assertEqual(list(case_dir.glob("*.pdf")), [])
                self.assert_cleaned(manager)

    def test_convert_docx_accepts_utf8_bom_before_stats_json(self):
        outputs = [
            (
                "bom_only",
                "\ufeff" + json.dumps({"pages": 3, "words": 150}),
                3,
                150,
            ),
            (
                "bom_after_console_noise",
                "fictional console line\r\n\ufeff"
                + json.dumps({"pages": 4, "words": 180}),
                4,
                180,
            ),
            (
                "bom_with_surrounding_whitespace",
                "fictional line\n  \ufeff  "
                + json.dumps({"pages": 1, "words": 20})
                + "  \r\n",
                1,
                20,
            ),
        ]
        for label, stdout, pages, words in outputs:
            with self.subTest(case=label):
                case_dir = self.new_case_dir()
                source = self.make_source("Jane_resume.docx", directory=case_dir)
                result, error, _calls, manager = self.run_convert(
                    source, stdout=stdout
                )
                self.assertIsNone(error)
                self.assertEqual(result["pages"], pages)
                self.assertEqual(result["words"], words)
                self.assert_cleaned(manager)

    def test_convert_docx_detects_source_modified_during_conversion(self):
        case_dir = self.new_case_dir()
        source = self.make_source("Jane_resume.docx", directory=case_dir)
        manager = WorkDirManager(self.root, self._counter)

        def fake_run(command, **kwargs):
            env = kwargs["env"]
            Path(env["JPH_PDF_PATH"]).write_bytes(VALID_PDF)
            source.write_bytes(source.read_bytes() + b" ")
            return SimpleNamespace(returncode=0, stdout='{"pages": 1, "words": 10}', stderr="")

        with patch("pdf_export._find_powershell", return_value="powershell.exe"), patch(
            "pdf_export.tempfile.mkdtemp", side_effect=manager.make
        ), patch("pdf_export.subprocess.run", side_effect=fake_run):
            with self.assertRaises(pdf_export.PdfExportError):
                pdf_export.convert_docx(source)
        self.assertEqual(list(case_dir.glob("*.pdf")), [])
        self.assert_cleaned(manager)

    def test_convert_docx_temp_dir_failure_is_chinese_safe(self):
        secret = "FICTIONAL_TEMP_DIR_ERROR_TOKEN_24680"
        source = self.make_source("Jane_resume.docx")
        with patch("pdf_export._find_powershell", return_value="powershell.exe"), patch(
            "pdf_export.tempfile.mkdtemp", side_effect=PermissionError(secret)
        ), patch("pdf_export.subprocess.run") as run_mock:
            with self.assertRaises(pdf_export.PdfExportError) as context:
                pdf_export.convert_docx(source)
            run_mock.assert_not_called()
        message = str(context.exception)
        self.assertRegex(message, r"[A-Za-z]{3,}")
        self.assertNotIn(secret, message)
        self.assertNotIn("Permission", message)
        self.assertEqual(list(source.parent.glob("*.pdf")), [])

    def test_warning_rules_for_resume_and_cover_letter_names(self):
        cases = [
            ("Jane_resume.docx", 2, 120, "none"),
            ("Jane_resume.docx", 3, 120, "resume_over_two"),
            ("Jane_resume.docx", 4, 120, "resume_over_limit"),
            ("我的简历.docx", 4, 120, "resume_over_limit"),
            ("Jane_coverletter.docx", 1, 299, "none"),
            ("Jane_coverletter.docx", 1, 300, "cover_words"),
            ("Jane_cover_letter.docx", 2, 100, "cover_pages"),
            ("Jane_cover-letter.docx", 1, 299, "none"),
            ("Cover letter.docx", 2, 300, "cover_both"),
            ("CoverLetter.docx", 2, 300, "cover_both"),
            ("other_document.docx", 5, 500, "none"),
        ]
        for name, pages, words, expected in cases:
            with self.subTest(name=name, pages=pages, words=words):
                case_dir = self.new_case_dir()
                source = self.make_source(name, directory=case_dir)
                result, error, _calls, manager = self.run_convert(
                    source, pages=pages, words=words
                )
                self.assertIsNone(error)
                warnings = result["warnings"]
                self.assertIsInstance(warnings, list)
                for warning in warnings:
                    self.assertIsInstance(warning, str)
                    self.assertRegex(warning, r"[A-Za-z]{3,}")
                if expected == "none":
                    self.assertEqual(warnings, [])
                elif expected == "resume_over_two":
                    self.assertEqual(len(warnings), 1)
                    self.assertIn("2", warnings[0])
                    self.assertIn("Recommended length", warnings[0])
                elif expected == "resume_over_limit":
                    self.assertTrue(warnings)
                    self.assertTrue(
                        any("3" in item and "limit" in item for item in warnings),
                        warnings,
                    )
                elif expected == "cover_words":
                    self.assertTrue(any("300" in item for item in warnings))
                elif expected == "cover_pages":
                    self.assertTrue(any("1" in item and " pages" in item for item in warnings))
                elif expected == "cover_both":
                    self.assertGreaterEqual(len(warnings), 2)
                    self.assertTrue(any(" pages" in item for item in warnings))
                    self.assertTrue(any("300" in item for item in warnings))
                self.assert_cleaned(manager)

    def test_missing_pdftoppm_does_not_affect_conversion(self):
        source = self.make_source("Jane_resume.docx")
        with patch("pdf_export.shutil.which", return_value=None):
            result, error, _calls, manager = self.run_convert(source)
        self.assertIsNone(error)
        self.assertTrue(result["path"].is_file())
        self.assert_cleaned(manager)

    @unittest.skipUnless(os.name == "nt", "Windows PowerShell lookup test")
    def test_find_powershell_prefers_system_windows_powershell_path(self):
        system_root = self.root / "Windows"
        expected = (
            system_root / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
        )
        expected.parent.mkdir(parents=True)
        expected.write_bytes(b"fictional powershell")
        with patch.dict(
            pdf_export.os.environ, {"SystemRoot": str(system_root)}
        ), patch(
            "pdf_export.shutil.which",
            return_value=r"C:\untrusted\powershell.exe",
        ) as which_mock:
            found = pdf_export._find_powershell()
        self.assertEqual(found, str(expected))
        which_mock.assert_not_called()

    @unittest.skipUnless(os.name == "nt", "Codex runtime fallback is Windows-only")
    def test_find_pdftoppm_uses_codex_runtime_appx_fallback(self):
        program_files = self.root / "ProgramFiles"
        windows_apps = program_files / "WindowsApps"
        windows_apps.mkdir(parents=True)
        older_dir, _older_exe = self.make_runtime_package(
            windows_apps,
            "OpenAI.CodexPrimaryRuntime_1.2.0.0_x64__3k8sg7r9htsxt",
        )
        newer_dir, newer_exe = self.make_runtime_package(
            windows_apps,
            "OpenAI.CodexPrimaryRuntime_1.10.0.0_x64__3k8sg7r9htsxt",
        )
        wrong_suffix_dir, _ = self.make_runtime_package(
            windows_apps,
            "OpenAI.CodexPrimaryRuntime_9.0.0.0_x64__wrongsuffix",
        )
        outside_dir, _ = self.make_runtime_package(
            self.root / "outside",
            "OpenAI.CodexPrimaryRuntime_8.0.0.0_x64__3k8sg7r9htsxt",
        )
        packages = [
            {
                "Name": "OpenAI.CodexPrimaryRuntime",
                "Version": "1.2.0.0",
                "InstallLocation": str(older_dir),
            },
            {
                "Name": "OpenAI.CodexPrimaryRuntime",
                "Version": "1.10.0.0",
                "InstallLocation": str(newer_dir),
            },
            {
                "Name": "OpenAI.CodexPrimaryRuntime",
                "Version": "9.0.0.0",
                "InstallLocation": str(wrong_suffix_dir),
            },
            {
                "Name": "OpenAI.CodexPrimaryRuntime",
                "Version": "8.0.0.0",
                "InstallLocation": str(outside_dir),
            },
        ]
        powershell = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
        before_path = os.environ.get("PATH")
        calls = []

        def fake_run(command, **kwargs):
            calls.append({"command": list(command), "kwargs": dict(kwargs)})
            return SimpleNamespace(
                returncode=0, stdout=json.dumps(packages), stderr=""
            )

        with patch.dict(
            pdf_export.os.environ, {"ProgramFiles": str(program_files)}
        ), patch("pdf_export.shutil.which", return_value=None), patch(
            "pdf_export._find_powershell", return_value=powershell
        ), patch(
            "pdf_export.subprocess.run", side_effect=fake_run
        ):
            found = pdf_export._find_pdftoppm()
            self.assertEqual(os.environ.get("PATH"), before_path)

        self.assertEqual(found, str(newer_exe.resolve()))
        self.assertTrue(Path(found).is_absolute())
        self.assertTrue(Path(found).is_file())
        self.assertEqual(len(calls), 1)
        call = calls[0]
        command = call["command"]
        kwargs = call["kwargs"]
        self.assertEqual(command[0], powershell)
        self.assertIn("-NoProfile", command)
        self.assertIn("-NonInteractive", command)
        self.assertEqual(command[command.index("-WindowStyle") + 1], "Hidden")
        self.assertIn(
            "Get-AppxPackage -Name 'OpenAI.CodexPrimaryRuntime*'",
            " ".join(command),
        )
        self.assertIs(kwargs.get("shell"), False)
        self.assertEqual(kwargs.get("stdin"), subprocess.DEVNULL)
        self.assertIs(kwargs.get("capture_output"), True)
        self.assertEqual(kwargs.get("timeout"), pdf_export._PDFTOPPM_LOOKUP_TIMEOUT_SECONDS)
        self.assertEqual(
            kwargs.get("creationflags"), getattr(subprocess, "CREATE_NO_WINDOW", 0)
        )

    @unittest.skipUnless(os.name == "nt", "Codex runtime fallback is Windows-only")
    def test_find_pdftoppm_rejects_untrusted_or_incomplete_codex_runtime(self):
        program_files = self.root / "ProgramFiles"
        windows_apps = program_files / "WindowsApps"
        windows_apps.mkdir(parents=True)
        missing_dir, _ = self.make_runtime_package(
            windows_apps,
            "OpenAI.CodexPrimaryRuntime_5.0.0.0_x64__3k8sg7r9htsxt",
            create_exe=False,
        )
        wrong_suffix_dir, _ = self.make_runtime_package(
            windows_apps,
            "OpenAI.CodexPrimaryRuntime_5.0.0.0_x64__wrongsuffix",
        )
        wrong_prefix_dir, _ = self.make_runtime_package(
            windows_apps,
            "Other.CodexPrimaryRuntime_5.0.0.0_x64__3k8sg7r9htsxt",
        )
        nested_dir, _ = self.make_runtime_package(
            windows_apps / "nested",
            "OpenAI.CodexPrimaryRuntime_5.0.0.0_x64__3k8sg7r9htsxt",
        )
        outside_dir, _ = self.make_runtime_package(
            self.root / "outside",
            "OpenAI.CodexPrimaryRuntime_5.0.0.0_x64__3k8sg7r9htsxt",
        )
        directory_exe_pkg = (
            windows_apps
            / "OpenAI.CodexPrimaryRuntime_4.0.0.0_x64__3k8sg7r9htsxt"
        )
        (
            directory_exe_pkg
            / "dependencies"
            / "native"
            / "poppler"
            / "Library"
            / "bin"
            / "pdftoppm.exe"
        ).mkdir(parents=True)
        packages = [
            {
                "Name": "OpenAI.CodexPrimaryRuntime",
                "Version": "5.0.0.0",
                "InstallLocation": str(missing_dir),
            },
            {
                "Name": "OpenAI.CodexPrimaryRuntime",
                "Version": "5.0.0.1",
                "InstallLocation": str(wrong_suffix_dir),
            },
            {
                "Name": "OpenAI.CodexPrimaryRuntime",
                "Version": "5.0.0.2",
                "InstallLocation": str(wrong_prefix_dir),
            },
            {
                "Name": "OpenAI.CodexPrimaryRuntime",
                "Version": "5.0.0.3",
                "InstallLocation": str(nested_dir),
            },
            {
                "Name": "OpenAI.CodexPrimaryRuntime",
                "Version": "5.0.0.4",
                "InstallLocation": str(outside_dir),
            },
            {
                "Name": "OpenAI.CodexPrimaryRuntime",
                "Version": "4.0.0.0",
                "InstallLocation": str(directory_exe_pkg),
            },
            {
                "Name": "OpenAI.CodexPrimaryRuntime",
                "Version": "3.0.0.0",
                "InstallLocation": "relative/OpenAI.CodexPrimaryRuntime_3.0.0.0_x64__3k8sg7r9htsxt",
            },
        ]
        with patch.dict(
            pdf_export.os.environ, {"ProgramFiles": str(program_files)}
        ), patch("pdf_export.shutil.which", return_value=None), patch(
            "pdf_export._find_powershell", return_value="powershell.exe"
        ), patch(
            "pdf_export.subprocess.run",
            return_value=SimpleNamespace(
                returncode=0, stdout=json.dumps(packages), stderr=""
            ),
        ) as run_mock:
            found = pdf_export._find_pdftoppm()
        self.assertIsNone(found)
        self.assertEqual(run_mock.call_count, 1)

    @unittest.skipUnless(os.name == "nt", "Codex runtime fallback is Windows-only")
    def test_find_pdftoppm_runtime_lookup_failures_return_none(self):
        secret = "FICTIONAL_LOOKUP_FAILURE_TOKEN_86420"
        scenarios = [
            ("no_powershell", None, None),
            (
                "timeout",
                "powershell.exe",
                subprocess.TimeoutExpired("powershell.exe", 1),
            ),
            ("os_error", "powershell.exe", OSError(secret)),
            (
                "nonzero",
                "powershell.exe",
                SimpleNamespace(returncode=1, stdout=secret, stderr=secret),
            ),
            (
                "invalid_json",
                "powershell.exe",
                SimpleNamespace(
                    returncode=0, stdout="\ufeffnot-json " + secret, stderr=secret
                ),
            ),
            (
                "empty_output",
                "powershell.exe",
                SimpleNamespace(returncode=0, stdout="", stderr=""),
            ),
        ]
        for label, powershell, outcome in scenarios:
            with self.subTest(case=label):
                with patch("pdf_export.shutil.which", return_value=None), patch(
                    "pdf_export._find_powershell", return_value=powershell
                ), patch("pdf_export.subprocess.run") as run_mock:
                    if isinstance(outcome, BaseException):
                        run_mock.side_effect = outcome
                    elif outcome is not None:
                        run_mock.return_value = outcome
                    found = pdf_export._find_pdftoppm()
                self.assertIsNone(found)
                if powershell is None:
                    run_mock.assert_not_called()
                else:
                    self.assertEqual(run_mock.call_count, 1)

    def test_word_script_contains_no_formatting_or_shell_invocation(self):
        script = pdf_export._WORD_SCRIPT
        self.assertNotIn("taskkill", script.lower())
        self.assertNotIn("stop-process", script.lower())
        self.assertNotIn("get-process", script.lower())
        self.assertNotIn("cmd /c", script.lower())
        source_code = Path(pdf_export.__file__).read_text(encoding="utf-8")
        self.assertNotIn("shell=True", source_code)

    def test_word_script_saves_and_restores_word_options_in_finally(self):
        script = pdf_export._WORD_SCRIPT
        save_update = "$updateLinksAtOpen = $word.Options.UpdateLinksAtOpen"
        save_confirm = "$confirmConversions = $word.Options.ConfirmConversions"
        set_update = "$word.Options.UpdateLinksAtOpen = $false"
        set_confirm = "$word.Options.ConfirmConversions = $false"
        restore_update = "$word.Options.UpdateLinksAtOpen = $updateLinksAtOpen"
        restore_confirm = "$word.Options.ConfirmConversions = $confirmConversions"
        for fragment in (
            save_update,
            save_confirm,
            set_update,
            set_confirm,
            restore_update,
            restore_confirm,
        ):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, script)
        self.assertLess(script.index(save_update), script.index(set_update))
        self.assertLess(script.index(save_confirm), script.index(set_confirm))
        finally_index = script.index("finally")
        close_index = script.index("$doc.Close($false)")
        quit_index = script.index("$word.Quit($false)")
        restore_update_index = script.index(restore_update)
        restore_confirm_index = script.index(restore_confirm)
        self.assertLess(finally_index, close_index)
        self.assertLess(close_index, restore_update_index)
        self.assertLess(restore_update_index, quit_index)
        self.assertLess(restore_confirm_index, quit_index)
        restore_block = script[close_index:quit_index]
        self.assertIn(
            "try { $word.Options.UpdateLinksAtOpen = $updateLinksAtOpen } catch { }",
            restore_block,
        )
        self.assertIn(
            "try { $word.Options.ConfirmConversions = $confirmConversions } catch { }",
            restore_block,
        )
        for forbidden in ("get-process", "stop-process", "taskkill", "winword"):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, script.lower())

    # ------------------------------------------------------------------ render_page

    def test_render_page_success_single_page_hidden_process(self):
        pdf = self.make_pdf("sample.pdf")
        original = pdf.read_bytes()
        expected_png = make_png(800, 1100)

        result, error, calls, manager = self.run_render(pdf, 3, png_bytes=expected_png)

        self.assertIsNone(error)
        self.assertEqual(result, expected_png)
        self.assertTrue(result.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertEqual(pdf.read_bytes(), original)
        self.assert_cleaned(manager)

        self.assertEqual(len(calls), 1)
        command = calls[0]["command"]
        kwargs = calls[0]["kwargs"]
        self.assertEqual(command[0], "pdftoppm.exe")
        self.assertIn("-png", command)
        self.assertEqual(command[command.index("-f") + 1], "3")
        self.assertEqual(command[command.index("-l") + 1], "3")
        self.assertEqual(command[command.index("-scale-to") + 1], str(pdf_export.RENDER_LONG_EDGE))
        self.assertEqual(command[-2], str(pdf.resolve()))
        prefix = Path(command[-1])
        self.assertEqual(prefix.parent, manager.created[0])
        self.assertIs(kwargs.get("shell"), False)
        self.assertEqual(kwargs.get("timeout"), pdf_export.RENDER_TIMEOUT_SECONDS)
        self.assertEqual(kwargs.get("creationflags"), getattr(subprocess, "CREATE_NO_WINDOW", 0))

    def test_render_page_uses_available_pdftoppm_lookup(self):
        pdf = self.make_pdf("sample.pdf")
        manager = WorkDirManager(self.root, self._counter)
        expected_png = make_png(1100, 500)

        def fake_run(command, **kwargs):
            prefix = Path(command[-1])
            page_arg = command[command.index("-f") + 1]
            (Path(str(prefix) + f"-{page_arg}.png")).write_bytes(expected_png)
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        with patch("pdf_export.shutil.which", return_value=r"C:\tools\pdftoppm.exe"), patch(
            "pdf_export.tempfile.mkdtemp", side_effect=manager.make
        ), patch("pdf_export.subprocess.run", side_effect=fake_run) as run_mock:
            data = pdf_export.render_page(pdf, 1)
        self.assertEqual(data, expected_png)
        self.assertTrue(run_mock.called)
        self.assert_cleaned(manager)

    def test_render_page_missing_tool_reports_clear_error(self):
        pdf = self.make_pdf("sample.pdf")
        with patch("pdf_export.shutil.which", return_value=None), patch(
            "pdf_export._find_powershell", return_value=None
        ), patch(
            "pdf_export.subprocess.run"
        ) as run_mock:
            with self.assertRaises(pdf_export.PdfExportError) as context:
                pdf_export.render_page(pdf, 1)
            run_mock.assert_not_called()
        message = str(context.exception)
        self.assertIn("pdftoppm", message)
        self.assertIn("Install Poppler", message)

    def test_render_page_validates_local_pdf_and_page(self):
        pdf = self.make_pdf("sample.pdf")
        missing = self.root / "missing.pdf"
        folder = self.root / "folder.pdf"
        folder.mkdir()
        bad_pdf = self.make_pdf("bad.pdf", content=b"not a pdf file")
        no_eof = self.make_pdf("no_eof.pdf", content=b"%PDF-1.4\nno eof marker")
        tiny = self.make_pdf("tiny.pdf", content=b"%PDF")

        page_cases = [0, -1, True, False, "1", 1.5, None]
        for page in page_cases:
            with self.subTest(page=page):
                with patch("pdf_export._find_pdftoppm", return_value="pdftoppm.exe"), patch(
                    "pdf_export.subprocess.run"
                ) as run_mock:
                    with self.assertRaises(ValueError):
                        pdf_export.render_page(pdf, page)
                    run_mock.assert_not_called()

        path_cases = [
            (None, ValueError),
            (missing, ValueError),
            (r"\\server\share\doc.pdf", ValueError),
            (folder, ValueError),
            (tiny, ValueError),
            (bad_pdf, pdf_export.PdfExportError),
            (no_eof, pdf_export.PdfExportError),
        ]
        for candidate, expected_error in path_cases:
            with self.subTest(path=candidate):
                with patch("pdf_export._find_pdftoppm", return_value="pdftoppm.exe"), patch(
                    "pdf_export.subprocess.run"
                ) as run_mock:
                    with self.assertRaises(expected_error):
                        pdf_export.render_page(candidate, 1)
                    run_mock.assert_not_called()

    def test_render_page_failures_clean_temp_and_hide_details(self):
        secret = "FICTIONAL_PDF_SECRET_TOKEN_98765"
        scenarios = [
            ("nonzero", {"returncode": 1, "stderr": secret, "stdout": secret}),
            ("timeout", {"timeout": True}),
            ("no_png", {"write_png": False, "stdout": secret}),
            ("bad_png", {"png_bytes": b"not a png image at all", "stderr": secret}),
            ("short_png", {"png_bytes": b"\x89PNG\r\n\x1a\n" + b"\x00" * 10}),
            ("wrong_chunk", {"png_bytes": b"\x89PNG\r\n\x1a\n" + b"\x00" * 40}),
            ("multiple_png", {"multiple": True}),
        ]
        for label, options in scenarios:
            with self.subTest(case=label):
                pdf = self.make_pdf(f"{label}.pdf")
                result, error, calls, manager = self.run_render(pdf, 1, **options)
                self.assertIsNone(result)
                self.assertIsInstance(error, pdf_export.PdfExportError)
                message = str(error)
                self.assertRegex(message, r"[A-Za-z]{3,}")
                self.assertNotIn(secret, message)
                self.assertEqual(len(calls), 1)
                self.assertEqual(calls[0]["kwargs"].get("timeout"), pdf_export.RENDER_TIMEOUT_SECONDS)
                self.assertIs(calls[0]["kwargs"].get("shell"), False)
                self.assert_cleaned(manager)

    def test_render_page_rejects_png_without_complete_image_data(self):
        ihdr = _png_ihdr(8, 8)
        compressed = zlib.compress(_png_raw(8, 8))
        cases = [
            ("header_only_33_bytes", make_png_header_only()),
            (
                "ihdr_iend_without_idat",
                PNG_SIGNATURE
                + _png_chunk(b"IHDR", ihdr)
                + _png_chunk(b"IEND", b""),
            ),
            (
                "truncated_without_iend",
                PNG_SIGNATURE
                + _png_chunk(b"IHDR", ihdr)
                + _png_chunk(b"IDAT", compressed),
            ),
            (
                "empty_idat",
                PNG_SIGNATURE
                + _png_chunk(b"IHDR", ihdr)
                + _png_chunk(b"IDAT", b"")
                + _png_chunk(b"IEND", b""),
            ),
            (
                "bad_idat_crc",
                PNG_SIGNATURE
                + _png_chunk(b"IHDR", ihdr)
                + _png_chunk(b"IDAT", compressed, crc=0)
                + _png_chunk(b"IEND", b""),
            ),
            (
                "bad_zlib_stream",
                PNG_SIGNATURE
                + _png_chunk(b"IHDR", ihdr)
                + _png_chunk(b"IDAT", b"not a zlib stream")
                + _png_chunk(b"IEND", b""),
            ),
            (
                "wrong_scanline_size",
                PNG_SIGNATURE
                + _png_chunk(b"IHDR", ihdr)
                + _png_chunk(b"IDAT", zlib.compress(b"\x00" * 5))
                + _png_chunk(b"IEND", b""),
            ),
            (
                "trailing_bytes_after_iend",
                make_png(8, 8) + b"extra",
            ),
        ]
        for label, png_bytes in cases:
            with self.subTest(case=label):
                pdf = self.make_pdf(f"{label}.pdf")
                result, error, calls, manager = self.run_render(
                    pdf, 1, png_bytes=png_bytes
                )
                self.assertIsNone(result)
                self.assertIsInstance(error, pdf_export.PdfExportError)
                self.assertRegex(str(error), r"[A-Za-z]{3,}")
                self.assertEqual(len(calls), 1)
                self.assert_cleaned(manager)

    def test_render_page_rejects_png_with_invalid_scanline_filter(self):
        width, height = 8, 8
        row_bytes = width * 3
        stride = row_bytes + 1
        raw = bytearray(stride * height)
        raw[stride * 2] = 5
        invalid_png = make_png_from_raw(width, height, raw)
        pdf = self.make_pdf("invalid_filter.pdf")
        result, error, calls, manager = self.run_render(
            pdf, 1, png_bytes=invalid_png
        )
        self.assertIsNone(result)
        self.assertIsInstance(error, pdf_export.PdfExportError)
        self.assertRegex(str(error), r"[A-Za-z]{3,}")
        self.assertEqual(len(calls), 1)
        self.assert_cleaned(manager)

        interlaced_valid = make_interlaced_png(width, height, invalid_filter=False)
        result, error, _calls, manager = self.run_render(
            self.make_pdf("valid_interlaced.pdf"), 1, png_bytes=interlaced_valid
        )
        self.assertIsNone(error)
        self.assertEqual(result, interlaced_valid)
        self.assert_cleaned(manager)

        interlaced_invalid = make_interlaced_png(width, height, invalid_filter=True)
        result, error, _calls, manager = self.run_render(
            self.make_pdf("invalid_interlaced.pdf"), 1, png_bytes=interlaced_invalid
        )
        self.assertIsNone(result)
        self.assertIsInstance(error, pdf_export.PdfExportError)
        self.assert_cleaned(manager)

    def test_render_page_png_palette_requirements(self):
        pdf = self.make_pdf("palette.pdf")
        missing_plte = make_indexed_png(include_plte=False)
        result, error, calls, manager = self.run_render(
            pdf, 1, png_bytes=missing_plte
        )
        self.assertIsNone(result)
        self.assertIsInstance(error, pdf_export.PdfExportError)
        self.assertRegex(str(error), r"[A-Za-z]{3,}")
        self.assertEqual(len(calls), 1)
        self.assert_cleaned(manager)

        valid_plte = make_indexed_png(include_plte=True)
        result, error, _calls, manager = self.run_render(
            self.make_pdf("valid_palette.pdf"), 1, png_bytes=valid_plte
        )
        self.assertIsNone(error)
        self.assertEqual(result, valid_plte)
        self.assert_cleaned(manager)

    def test_render_page_temp_dir_failure_is_chinese_safe(self):
        secret = "FICTIONAL_RENDER_TEMP_ERROR_TOKEN_13579"
        pdf = self.make_pdf("sample.pdf")
        with patch("pdf_export._find_pdftoppm", return_value="pdftoppm.exe"), patch(
            "pdf_export.tempfile.mkdtemp", side_effect=PermissionError(secret)
        ), patch("pdf_export.subprocess.run") as run_mock:
            with self.assertRaises(pdf_export.PdfExportError) as context:
                pdf_export.render_page(pdf, 1)
            run_mock.assert_not_called()
        message = str(context.exception)
        self.assertRegex(message, r"[A-Za-z]{3,}")
        self.assertNotIn(secret, message)
        self.assertNotIn("Permission", message)


if __name__ == "__main__":
    unittest.main()
