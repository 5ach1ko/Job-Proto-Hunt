"""Local DOCX to PDF conversion and single-page PDF rendering.

The conversion uses a fixed PowerShell script to drive a dedicated, hidden
Microsoft Word COM instance.  No user supplied text is interpolated into the
script; paths are passed through child process environment variables.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import zipfile
import zlib
from pathlib import Path
from xml.etree import ElementTree

WORD_TIMEOUT_SECONDS = 180
RENDER_TIMEOUT_SECONDS = 45
RENDER_LONG_EDGE = 1100
_PDFTOPPM_LOOKUP_TIMEOUT_SECONDS = 10
_PDFTOPPM_CODEX_PACKAGE_PREFIX = "OpenAI.CodexPrimaryRuntime"
_PDFTOPPM_CODEX_PACKAGE_SUFFIX = "__3k8sg7r9htsxt"
_PDFTOPPM_RELATIVE_PATH = (
    "dependencies",
    "native",
    "poppler",
    "Library",
    "bin",
    "pdftoppm.exe",
)
_PDFTOPPM_APPX_QUERY = (
    "Get-AppxPackage -Name 'OpenAI.CodexPrimaryRuntime*' | "
    "Select-Object Name, Version, InstallLocation | ConvertTo-Json -Compress"
)
MAX_DOCX_TOTAL_BYTES = 100 * 1024 * 1024
MAX_DOCX_FILE_BYTES = 100 * 1024 * 1024
_FILE_ATTRIBUTE_TEMPORARY = getattr(stat, "FILE_ATTRIBUTE_TEMPORARY", 0x100)
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_CONTENT_TYPES_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
_DOCX_MAIN_CONTENT_TYPE = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
)
_WORD_NAMESPACES = {
    "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
    "http://purl.oclc.org/ooxml/wordprocessingml/main",
}
_WORD_BODY_CONTENT_TAGS = {
    "p",
    "tbl",
    "sdt",
    "altChunk",
    "customXml",
    "ins",
    "del",
    "moveFrom",
    "moveTo",
}
_WORD_BODY_ALLOWED_TAGS = _WORD_BODY_CONTENT_TAGS | {
    "bookmarkStart",
    "bookmarkEnd",
    "permStart",
    "permEnd",
    "proofErr",
    "moveFromRangeStart",
    "moveFromRangeEnd",
    "moveToRangeStart",
    "moveToRangeEnd",
    "commentRangeStart",
    "commentRangeEnd",
    "oMath",
    "oMathPara",
    "sectPr",
}
_PNG_CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}
_PNG_BIT_DEPTHS = {
    0: {1, 2, 4, 8, 16},
    2: {8, 16},
    3: {1, 2, 4, 8},
    4: {8, 16},
    6: {8, 16},
}
_PNG_ADAM7_PASSES = (
    (0, 0, 8, 8),
    (4, 0, 8, 8),
    (0, 4, 4, 8),
    (2, 0, 4, 4),
    (0, 2, 2, 4),
    (1, 0, 2, 2),
    (0, 1, 1, 2),
)

_WORD_SCRIPT = r"""$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$docxPath = $env:JPH_DOCX_PATH
$pdfPath = $env:JPH_PDF_PATH
if ([string]::IsNullOrWhiteSpace($docxPath) -or [string]::IsNullOrWhiteSpace($pdfPath)) {
    throw 'missing input paths'
}

$word = $null
$doc = $null
$updateLinksAtOpen = $null
$confirmConversions = $null
$savedUpdateLinksAtOpen = $false
$savedConfirmConversions = $false
try {
    $word = New-Object -ComObject Word.Application
    $word.Visible = $false
    $word.DisplayAlerts = 0
    $word.AutomationSecurity = 3
    $updateLinksAtOpen = $word.Options.UpdateLinksAtOpen
    $savedUpdateLinksAtOpen = $true
    $confirmConversions = $word.Options.ConfirmConversions
    $savedConfirmConversions = $true
    $word.Options.UpdateLinksAtOpen = $false
    $word.Options.ConfirmConversions = $false

    # Parameters: FileName, ConfirmConversions=false, ReadOnly=true, AddToRecentFiles=false
    $doc = $word.Documents.Open($docxPath, $false, $true, $false)
    if ($null -eq $doc) {
        throw 'failed to open document'
    }

    $pages = [int]$doc.ComputeStatistics(2)
    $words = [int]$doc.ComputeStatistics(0)
    if ($pages -lt 1 -or $words -lt 0) {
        throw 'invalid document statistics'
    }

    # wdExportFormatPDF = 17
    $doc.ExportAsFixedFormat($pdfPath, 17)

    Write-Output (ConvertTo-Json -Compress @{ pages = $pages; words = $words })
}
finally {
    if ($null -ne $doc) {
        try { $doc.Close($false) } catch { }
        try { [void][System.Runtime.InteropServices.Marshal]::FinalReleaseComObject($doc) } catch { }
        $doc = $null
    }
    if ($null -ne $word) {
        if ($savedUpdateLinksAtOpen) {
            try { $word.Options.UpdateLinksAtOpen = $updateLinksAtOpen } catch { }
        }
        if ($savedConfirmConversions) {
            try { $word.Options.ConfirmConversions = $confirmConversions } catch { }
        }
        try { $word.Quit($false) } catch { }
        try { [void][System.Runtime.InteropServices.Marshal]::FinalReleaseComObject($word) } catch { }
        $word = $null
    }
    [GC]::Collect()
    [GC]::WaitForPendingFinalizers()
}
"""


class PdfExportError(RuntimeError):
    """Raised when the local conversion or rendering pipeline fails."""


def _is_local_path(path):
    """Return True only for local filesystem paths (no UNC/device paths)."""
    text = str(path)
    if text.startswith("\\\\") or text.startswith("//"):
        return False
    if os.name == "nt":
        drive, _rest = os.path.splitdrive(text)
        if len(drive) == 2 and drive[1] == ":":
            try:
                import ctypes

                drive_type = ctypes.windll.kernel32.GetDriveTypeW(drive + "\\")
                if drive_type == 4:  # DRIVE_REMOTE
                    return False
            except Exception:
                pass
    return True


def _resolve_local(raw, message):
    try:
        path = Path(raw)
    except (TypeError, ValueError):
        raise ValueError(message) from None
    if not _is_local_path(path):
        raise ValueError(message)
    try:
        resolved = path.expanduser().resolve(strict=False)
    except (OSError, RuntimeError, ValueError):
        raise ValueError(message) from None
    if not _is_local_path(resolved):
        raise ValueError(message)
    return resolved


def _split_xml_tag(tag):
    if not isinstance(tag, str):
        return None, None
    if tag.startswith("{"):
        end = tag.find("}")
        if end == -1:
            return None, None
        return tag[1:end], tag[end + 1:]
    return "", tag


def _validate_content_types_xml(data):
    invalid = ValueError("Invalid DOCX document.")
    if not data.strip():
        raise invalid
    try:
        root = ElementTree.fromstring(data)
    except (ElementTree.ParseError, LookupError, UnicodeError, ValueError):
        raise invalid from None
    namespace, local = _split_xml_tag(root.tag)
    if namespace != _CONTENT_TYPES_NS or local != "Types":
        raise invalid
    has_document = False
    for child in root:
        child_ns, child_local = _split_xml_tag(child.tag)
        if child_ns != _CONTENT_TYPES_NS:
            raise invalid
        if child_local == "Override":
            part_name = child.attrib.get("PartName")
            content_type = child.attrib.get("ContentType")
            if not part_name or not content_type:
                raise invalid
            if part_name.strip().lower() == "/word/document.xml":
                if content_type.strip() != _DOCX_MAIN_CONTENT_TYPE:
                    raise invalid
                has_document = True
        elif child_local == "Default":
            extension = child.attrib.get("Extension")
            content_type = child.attrib.get("ContentType")
            if not extension or not content_type:
                raise invalid
        else:
            raise invalid
    if not has_document:
        raise invalid


def _validate_document_xml(data):
    invalid = ValueError("Invalid DOCX document.")
    if not data.strip():
        raise invalid
    try:
        root = ElementTree.fromstring(data)
    except (ElementTree.ParseError, LookupError, UnicodeError, ValueError):
        raise invalid from None
    namespace, local = _split_xml_tag(root.tag)
    if local != "document" or namespace not in _WORD_NAMESPACES:
        raise invalid
    body = None
    body_count = 0
    for child in root:
        child_ns, child_local = _split_xml_tag(child.tag)
        if child_local == "body" and child_ns == namespace:
            body = child
            body_count += 1
    if body_count != 1:
        raise invalid
    if body.text and body.text.strip():
        raise invalid
    has_content = False
    for child in body:
        child_ns, child_local = _split_xml_tag(child.tag)
        if child_ns != namespace:
            raise invalid
        if child_local not in _WORD_BODY_ALLOWED_TAGS:
            raise invalid
        if child.tail and child.tail.strip():
            raise invalid
        if child_local in _WORD_BODY_CONTENT_TAGS:
            has_content = True
    if not has_content:
        raise invalid


def _validate_source(source):
    if source is None:
        raise ValueError("Choose a local DOCX file.")
    src = _resolve_local(source, "Choose a local DOCX file.")
    if src.name.startswith("~$"):
        raise ValueError("Select a saved DOCX, not a temporary Word file.")
    if src.suffix.lower() != ".docx":
        raise ValueError("Only DOCX files are supported.")
    try:
        info = src.stat()
    except OSError:
        raise ValueError("Source DOCX missing or inaccessible.") from None
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("Invalid DOCX path.")
    if info.st_size <= 0 or info.st_size > MAX_DOCX_FILE_BYTES:
        raise ValueError("DOCX empty or too large.")
    if getattr(info, "st_file_attributes", 0) & _FILE_ATTRIBUTE_TEMPORARY:
        raise ValueError("Select a saved DOCX file.")
    if not zipfile.is_zipfile(src):
        raise ValueError("Invalid DOCX document.")
    try:
        with zipfile.ZipFile(src) as archive:
            names = set(archive.namelist())
            if "word/document.xml" not in names or "[Content_Types].xml" not in names:
                raise ValueError("Invalid DOCX document.")
            total = 0
            for entry in archive.infolist():
                total += entry.file_size
                if total > MAX_DOCX_TOTAL_BYTES:
                    raise ValueError("DOCX too large to convert safely.")
            document_xml = archive.read("word/document.xml")
            content_types_xml = archive.read("[Content_Types].xml")
            _validate_content_types_xml(content_types_xml)
            _validate_document_xml(document_xml)
            if not document_xml.strip():
                raise ValueError("Source DOCX is empty.")
    except ValueError:
        raise
    except (
        zipfile.BadZipFile,
        OSError,
        KeyError,
        RuntimeError,
        NotImplementedError,
        EOFError,
        LookupError,
        UnicodeError,
        zlib.error,
    ):
        raise ValueError("Invalid DOCX document.") from None
    return src


def _validate_output_dir(output_dir, source):
    if output_dir is None:
        return source.parent
    out = _resolve_local(output_dir, "Choose a local output folder.")
    try:
        is_dir = out.is_dir()
    except OSError:
        is_dir = False
    if not is_dir:
        raise ValueError("Output folder missing or invalid.")
    return out


def _find_powershell():
    if os.name == "nt":
        system = _find_system_powershell()
        if system:
            return system
    for name in ("powershell.exe", "powershell"):
        found = shutil.which(name)
        if found:
            return found
    return None


def _find_system_powershell():
    root = os.environ.get("SystemRoot") or r"C:\Windows"
    candidate = Path(root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    try:
        if candidate.is_file():
            return str(candidate)
    except OSError:
        pass
    return None


def _path_is_within(path, root):
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _parse_package_version(value):
    if not isinstance(value, str):
        return None
    parts = value.strip().split(".")
    if not parts or any(not part.isdigit() for part in parts):
        return None
    return tuple(int(part) for part in parts)


def _package_field(package, key):
    if key in package:
        return package[key]
    lowered = key.lower()
    for candidate_key, value in package.items():
        if isinstance(candidate_key, str) and candidate_key.lower() == lowered:
            return value
    return None


def _select_codex_runtime_pdftoppm(stdout):
    text = stdout if isinstance(stdout, str) else ""
    text = text.strip().lstrip("\ufeff").strip()
    if not text:
        return None
    try:
        payload = json.loads(text)
    except ValueError:
        return None
    if isinstance(payload, dict):
        packages = [payload]
    elif isinstance(payload, list):
        packages = payload
    else:
        return None

    program_files = os.environ.get("ProgramFiles") or r"C:\Program Files"
    try:
        root = (Path(program_files) / "WindowsApps").resolve(strict=False)
    except (OSError, RuntimeError, TypeError, ValueError):
        return None

    valid = []
    for package in packages:
        if not isinstance(package, dict):
            continue
        name = _package_field(package, "Name")
        version = _parse_package_version(_package_field(package, "Version"))
        install_raw = _package_field(package, "InstallLocation")
        if not isinstance(name, str) or not name.startswith(_PDFTOPPM_CODEX_PACKAGE_PREFIX):
            continue
        if version is None:
            continue
        if not isinstance(install_raw, str) or not install_raw.strip():
            continue
        try:
            install_path = Path(install_raw)
        except (OSError, TypeError, ValueError):
            continue
        if not install_path.is_absolute():
            continue
        try:
            install_dir = install_path.resolve(strict=False)
        except (OSError, RuntimeError, ValueError):
            continue
        if install_dir.parent != root:
            continue
        dirname = install_dir.name
        if not dirname.startswith(_PDFTOPPM_CODEX_PACKAGE_PREFIX):
            continue
        if not dirname.endswith(_PDFTOPPM_CODEX_PACKAGE_SUFFIX):
            continue
        try:
            if not install_dir.is_dir():
                continue
        except OSError:
            continue
        candidate = install_dir.joinpath(*_PDFTOPPM_RELATIVE_PATH)
        try:
            resolved_candidate = candidate.resolve(strict=False)
        except (OSError, RuntimeError, ValueError):
            continue
        if not _path_is_within(resolved_candidate, install_dir):
            continue
        try:
            if not resolved_candidate.is_file():
                continue
        except OSError:
            continue
        if not resolved_candidate.is_absolute():
            continue
        valid.append((version, resolved_candidate))
    if not valid:
        return None
    _version, best_path = max(valid, key=lambda item: item[0])
    return str(best_path)


def _find_pdftoppm_in_codex_runtime():
    try:
        powershell = _find_powershell()
        if not powershell:
            return None
        completed = subprocess.run(
            [
                str(powershell),
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-WindowStyle",
                "Hidden",
                "-Command",
                _PDFTOPPM_APPX_QUERY,
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_PDFTOPPM_LOOKUP_TIMEOUT_SECONDS,
            creationflags=_creation_flags(),
            shell=False,
        )
    except (OSError, subprocess.SubprocessError, RuntimeError, TypeError, ValueError):
        return None
    if getattr(completed, "returncode", 1) != 0:
        return None
    return _select_codex_runtime_pdftoppm(getattr(completed, "stdout", ""))


def _find_pdftoppm():
    for name in ("pdftoppm.exe", "pdftoppm"):
        found = shutil.which(name)
        if found:
            return found
    if os.name == "nt":
        return _find_pdftoppm_in_codex_runtime()
    return None


def _creation_flags():
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _check_pdf_file(path):
    try:
        info = path.stat()
        if not path.is_file() or info.st_size < 8:
            raise PdfExportError("Invalid generated PDF.")
        with open(path, "rb") as handle:
            head = handle.read(1024)
            handle.seek(max(0, info.st_size - 2048))
            tail = handle.read()
    except PdfExportError:
        raise
    except OSError:
        raise PdfExportError("PDF file unreadable.") from None
    if not head.startswith(b"%PDF-"):
        raise PdfExportError("PDF file header invalid.")
    marker = tail.rfind(b"%%EOF")
    if marker == -1:
        raise PdfExportError("PDF file incomplete. End marker missing.")
    if tail[marker + 5:].strip(b" \t\r\n\x0b\x0c\x00"):
        raise PdfExportError("PDF file ends unexpectedly.")


def _parse_stats(stdout):
    text = stdout if isinstance(stdout, str) else ""
    lines = [part.strip().lstrip("\ufeff").strip() for part in text.splitlines()]
    for line in reversed([part for part in lines if part]):
        if not (line.startswith("{") and line.endswith("}")):
            continue
        try:
            data = json.loads(line)
        except ValueError:
            continue
        if not isinstance(data, dict):
            break
        pages = data.get("pages")
        words = data.get("words")
        if isinstance(pages, bool) or isinstance(words, bool):
            break
        if isinstance(pages, int) and isinstance(words, int) and pages >= 1 and words >= 0:
            return pages, words
        break
    raise PdfExportError("Word Invalid page or word count.")


def _build_warnings(filename, pages, words):
    warnings = []
    lower = filename.lower()
    normalized = re.sub(r"[\s_\-]+", "", lower)
    is_resume = ("resume" in lower) or ("简历" in filename)
    is_cover = ("coverletter" in normalized) or ("求职信" in filename)
    if is_resume:
        if pages > 3:
            warnings.append(f"Resume exceeds the 3-page limit ({pages} pages). Shorten before export.")
        elif pages > 2:
            warnings.append(f"Resume: {pages} pages. Review layout. Recommended length: 2 pages.")
    if is_cover:
        if pages > 1:
            warnings.append(f"Cover letter: {pages} pages. Shorten to 1 page.")
        if words >= 300:
            warnings.append(f"Cover letter: {words} words. Shorten to under 300 words.")
    return warnings


def _publish_pdf(source_pdf, out_dir, stem):
    stem = stem or "document"
    for index in range(1, 10000):
        name = f"{stem}.pdf" if index == 1 else f"{stem}_{index}.pdf"
        target = out_dir / name
        try:
            handle = open(target, "xb")
        except FileExistsError:
            continue
        except OSError:
            raise PdfExportError("Cannot write PDF.") from None
        try:
            with handle:
                with open(source_pdf, "rb") as source_handle:
                    shutil.copyfileobj(source_handle, handle)
                handle.flush()
                os.fsync(handle.fileno())
        except OSError:
            try:
                target.unlink()
            except OSError:
                pass
            raise PdfExportError("PDF write failed.") from None
        except BaseException:
            try:
                target.unlink()
            except OSError:
                pass
            raise
        return target.resolve()
    raise PdfExportError("Too many PDFs with the same name.")


def _png_row_layouts(width, height, channels, bit_depth, interlace):
    if interlace == 0:
        return [((width * channels * bit_depth + 7) // 8, height)]
    layouts = []
    for x0, y0, dx, dy in _PNG_ADAM7_PASSES:
        if width <= x0 or height <= y0:
            continue
        pass_width = (width - x0 + dx - 1) // dx
        pass_height = (height - y0 + dy - 1) // dy
        if pass_width <= 0 or pass_height <= 0:
            continue
        row_bytes = (pass_width * channels * bit_depth + 7) // 8
        layouts.append((row_bytes, pass_height))
    return layouts


def _validate_png_bytes(data):
    invalid = PdfExportError("PDF Invalid page image.")
    if len(data) < len(_PNG_SIGNATURE) + 12 or not data.startswith(_PNG_SIGNATURE):
        raise invalid
    position = len(_PNG_SIGNATURE)
    total = len(data)
    seen_ihdr = False
    seen_plte = False
    seen_idat = False
    seen_iend = False
    width = height = bit_depth = color_type = interlace = 0
    idat_parts = []
    while position < total:
        if position + 8 > total:
            raise invalid
        length = int.from_bytes(data[position:position + 4], "big")
        chunk_type = data[position + 4:position + 8]
        if length > total - (position + 12):
            raise invalid
        chunk_data_end = position + 8 + length
        chunk_data = data[position + 8:chunk_data_end]
        expected_crc = int.from_bytes(data[chunk_data_end:chunk_data_end + 4], "big")
        if (zlib.crc32(chunk_type + chunk_data) & 0xFFFFFFFF) != expected_crc:
            raise invalid
        if not all((65 <= value <= 90) or (97 <= value <= 122) for value in chunk_type):
            raise invalid
        if not seen_ihdr:
            if chunk_type != b"IHDR" or length != 13:
                raise invalid
            width = int.from_bytes(chunk_data[0:4], "big")
            height = int.from_bytes(chunk_data[4:8], "big")
            bit_depth = chunk_data[8]
            color_type = chunk_data[9]
            compression_method = chunk_data[10]
            filter_method = chunk_data[11]
            interlace = chunk_data[12]
            if width <= 0 or height <= 0:
                raise PdfExportError("PDF Invalid page dimensions.")
            if color_type not in _PNG_CHANNELS or bit_depth not in _PNG_BIT_DEPTHS[color_type]:
                raise invalid
            if compression_method != 0 or filter_method != 0 or interlace not in (0, 1):
                raise invalid
            seen_ihdr = True
        elif chunk_type == b"IHDR":
            raise invalid
        elif chunk_type == b"PLTE":
            if seen_plte or seen_idat or length == 0 or length % 3 != 0 or length > 768:
                raise invalid
            if color_type == 3:
                if (length // 3) > (1 << bit_depth):
                    raise invalid
            elif color_type in (0, 4):
                raise invalid
            seen_plte = True
        elif chunk_type == b"IDAT":
            seen_idat = True
            idat_parts.append(chunk_data)
        elif chunk_type == b"IEND":
            if length != 0:
                raise invalid
            seen_iend = True
            position = chunk_data_end + 4
            break
        position = chunk_data_end + 4
    if not (seen_ihdr and seen_idat and seen_iend) or position != total:
        raise invalid
    if color_type == 3 and not seen_plte:
        raise invalid
    compressed = b"".join(idat_parts)
    if not compressed:
        raise invalid
    channels = _PNG_CHANNELS[color_type]
    row_layouts = _png_row_layouts(width, height, channels, bit_depth, interlace)
    expected_size = sum((row_bytes + 1) * rows for row_bytes, rows in row_layouts)
    limit = 128 * 1024 * 1024
    if expected_size <= 0 or expected_size > limit:
        raise invalid
    try:
        decompressor = zlib.decompressobj()
        raw = decompressor.decompress(compressed, expected_size + 1)
        if len(raw) > expected_size or decompressor.unconsumed_tail:
            raise invalid
        raw += decompressor.flush()
    except zlib.error:
        raise invalid from None
    if len(raw) != expected_size:
        raise invalid
    if not decompressor.eof or decompressor.unused_data:
        raise invalid
    offset = 0
    for row_bytes, rows in row_layouts:
        stride = row_bytes + 1
        for _ in range(rows):
            if raw[offset] > 4:
                raise invalid
            offset += stride
    if offset != expected_size:
        raise invalid
    return width, height


def convert_docx(source, output_dir=None):
    """Convert a local DOCX to PDF with a hidden Word COM instance.

    Returns a dict with keys: path (absolute Path), pages (positive int),
    words (non-negative int), warnings (list of English strings).
    """
    src = _validate_source(source)
    out_dir = _validate_output_dir(output_dir, src)
    if os.name != "nt":
        raise PdfExportError("Conversion requires Microsoft Word on Windows.")
    powershell = _find_powershell()
    if not powershell:
        raise PdfExportError("PowerShell missing. Cannot start Word.")
    try:
        before = src.stat()
    except OSError:
        raise ValueError("Source DOCX missing or inaccessible.") from None

    temp_dir = None
    try:
        try:
            temp_dir = Path(tempfile.mkdtemp(prefix="jph_pdf_"))
        except OSError:
            raise PdfExportError("Cannot create conversion folder.") from None
        script_path = temp_dir / "convert.ps1"
        try:
            script_path.write_text(_WORD_SCRIPT, encoding="ascii")
        except OSError:
            raise PdfExportError("Cannot prepare conversion script.") from None
        temp_pdf = temp_dir / "export.pdf"

        env = os.environ.copy()
        env["JPH_DOCX_PATH"] = str(src)
        env["JPH_PDF_PATH"] = str(temp_pdf)

        command = [
            str(powershell),
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-WindowStyle",
            "Hidden",
            "-File",
            str(script_path),
        ]
        try:
            completed = subprocess.run(
                command,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                cwd=str(temp_dir),
                timeout=WORD_TIMEOUT_SECONDS,
                creationflags=_creation_flags(),
                shell=False,
            )
        except subprocess.TimeoutExpired:
            raise PdfExportError("Word Timed out. Retry or export manually.") from None
        except OSError:
            raise PdfExportError("Cannot start Word conversion.") from None

        if completed.returncode != 0:
            raise PdfExportError("Word Conversion failed. Check that Word can open the file.")
        _check_pdf_file(temp_pdf)
        pages, words = _parse_stats(completed.stdout)

        try:
            after = src.stat()
        except OSError:
            raise PdfExportError("DOCX inaccessible during conversion.") from None
        if after.st_size != before.st_size or after.st_mtime_ns != before.st_mtime_ns:
            raise PdfExportError("Source changed. Export cancelled.")

        target = _publish_pdf(temp_pdf, out_dir, src.stem)
        warnings = _build_warnings(src.name, pages, words)
        return {
            "path": target,
            "pages": pages,
            "words": words,
            "warnings": warnings,
        }
    finally:
        if temp_dir is not None:
            shutil.rmtree(temp_dir, ignore_errors=True)


def _validate_pdf_path(pdf_path):
    if pdf_path is None:
        raise ValueError("Choose a valid local PDF.")
    path = _resolve_local(pdf_path, "Choose a valid local PDF.")
    try:
        info = path.stat()
    except OSError:
        raise ValueError("PDF file missing or inaccessible.") from None
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("PDF path is not a valid file.")
    if info.st_size < 8:
        raise ValueError("PDF file invalid.")
    return path


def render_page(pdf_path, page):
    """Render one page of a local PDF to PNG bytes using pdftoppm.exe."""
    path = _validate_pdf_path(pdf_path)
    if isinstance(page, bool) or not isinstance(page, int) or page < 1:
        raise ValueError("Enter a positive page number starting at 1.")
    _check_pdf_file(path)
    executable = _find_pdftoppm()
    if not executable:
        raise PdfExportError("Install Poppler and add pdftoppm.exe to PATH for previews.")

    temp_dir = None
    try:
        try:
            temp_dir = Path(tempfile.mkdtemp(prefix="jph_render_"))
        except OSError:
            raise PdfExportError("Cannot create preview folder.") from None
        prefix = temp_dir / "page"
        command = [
            str(executable),
            "-png",
            "-f",
            str(page),
            "-l",
            str(page),
            "-scale-to",
            str(RENDER_LONG_EDGE),
            str(path),
            str(prefix),
        ]
        try:
            completed = subprocess.run(
                command,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                cwd=str(temp_dir),
                timeout=RENDER_TIMEOUT_SECONDS,
                creationflags=_creation_flags(),
                shell=False,
            )
        except subprocess.TimeoutExpired:
            raise PdfExportError("PDF Page conversion timed out. Retry later.") from None
        except OSError:
            raise PdfExportError("Cannot start pdftoppm.exe.") from None

        if completed.returncode != 0:
            raise PdfExportError("PDF Check the page number and PDF integrity.")
        outputs = sorted(item for item in temp_dir.glob("page*.png") if item.is_file())
        if not outputs:
            raise PdfExportError("PDF No image produced.")
        if len(outputs) != 1:
            raise PdfExportError("PDF Unexpected temporary files.")
        try:
            data = outputs[0].read_bytes()
        except OSError:
            raise PdfExportError("Cannot read rendered page.") from None
        _validate_png_bytes(data)
        return data
    finally:
        if temp_dir is not None:
            shutil.rmtree(temp_dir, ignore_errors=True)
