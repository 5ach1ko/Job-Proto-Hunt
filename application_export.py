"""Export tailored application materials while preserving the original DOCX layout."""
import io
import os
import re
import stat
import zipfile
from ipaddress import ip_address
from pathlib import Path
from urllib.parse import urlsplit
from xml.dom import minidom, Node
from xml.etree import ElementTree
from xml.parsers.expat import ExpatError
from xml.sax.saxutils import escape

import job_fit
import material_paths

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
W_TAG = "{" + W_NS + "}"
_HOST_LABEL = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")
_IPV4_LITERAL = re.compile(r"^\d+(?:\.\d+){3}$")
_BAD_PERCENT = re.compile(r"%(?![0-9A-Fa-f]{2})")
_PERCENT_BYTE = re.compile(r"%([0-9A-Fa-f]{2})")
_NUMBERED_EDIT_ID = re.compile(r"^R([1-9][0-9]*)$")
_HIDDEN_PROPS = ("vanish", "specVanish", "webHidden")
_MAX_DOCX_TOTAL_BYTES = 50 * 1024 * 1024


def _valid_xml_text(value):
    for ch in value:
        code = ord(ch)
        if code in (0x09, 0x0A, 0x0D):
            continue
        if code < 0x20 or 0x7F <= code <= 0x9F:
            return False
        if 0xD800 <= code <= 0xDFFF or code in (0xFFFE, 0xFFFF):
            return False
    return True


def _normalize_text(text):
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = []
    for line in text.split("\n"):
        line = " ".join(line.split())
        if line:
            lines.append(line)
    return "\n".join(lines).strip()


def _escape_xml(text):
    return escape(text, {'"': "&quot;", "'": "&apos;"})


def _folder_name(job):
    return material_paths.folder_name(job)


def _present(value):
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    return True


def _valid_hostname(host):
    if not isinstance(host, str) or not host:
        return False
    if not host.isascii():
        try:
            host = host.encode("idna").decode("ascii")
        except (UnicodeError, ValueError):
            return False
    if not host or len(host) > 253 or "%" in host:
        return False
    if ":" in host:
        try:
            return ip_address(host).version == 6
        except ValueError:
            return False
    if _IPV4_LITERAL.fullmatch(host):
        try:
            return ip_address(host).version == 4
        except ValueError:
            return False
    if "." not in host or host.startswith(".") or host.endswith("."):
        return False
    labels = host.split(".")
    if any(not _HOST_LABEL.fullmatch(label) for label in labels):
        return False
    if len(labels[-1]) < 2 or labels[-1].isdigit():
        return False
    return True


def _validate_apply_url(value):
    if not isinstance(value, str):
        raise ValueError("Invalid application URL.")
    if not value or len(value) > 2048:
        raise ValueError("Application URL is empty or too long.")
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ValueError("Application URL contains whitespace or control characters.")
    if "\\" in value or any(ch in value for ch in '<>"\'`|{}^'):
        raise ValueError("Unsafe characters in application URL.")
    if _BAD_PERCENT.search(value):
        raise ValueError("Invalid percent encoding in application URL.")
    for match in _PERCENT_BYTE.finditer(value):
        octet = int(match.group(1), 16)
        if octet < 0x20 or octet == 0x7F:
            raise ValueError("Invalid percent encoding in application URL.")
    try:
        parts = urlsplit(value)
        host = parts.hostname
        parts.port
    except ValueError:
        raise ValueError("Invalid application URL.") from None
    if parts.scheme.lower() not in ("http", "https"):
        raise ValueError("Application URL must use HTTP or HTTPS.")
    if not parts.netloc or not host or not _valid_hostname(host):
        raise ValueError("Invalid domain or host in application URL.")
    if parts.username is not None or parts.password is not None:
        raise ValueError("URL must not contain credentials.")
    if any(ch in parts.path or ch in parts.query or ch in parts.fragment
           for ch in "[]"):
        raise ValueError("Unsafe characters in application URL.")
    return value


def _choose_apply_url(job):
    easy_apply = bool(job.get("easy_apply"))
    raw_sources = job.get("sources")
    sources = [item for item in raw_sources if isinstance(item, dict)] if isinstance(raw_sources, list) else []
    if easy_apply:
        easy_sources = [item for item in sources if item.get("easy_apply")]
        candidates = [item.get("source_url") for item in easy_sources]
        if not sources:
            candidates.append(job.get("source_url"))
    else:
        candidates = [job.get("apply_url")]
        for item in sources:
            candidates.append(item.get("apply_url"))
        for item in sources:
            candidates.append(item.get("source_url"))
        candidates.append(job.get("source_url"))
    for candidate in candidates:
        if _present(candidate):
            return _validate_apply_url(candidate)
    if easy_apply:
        raise ValueError("Easy Apply Export blocked. Valid posting URL required.")
    raise ValueError("Missing valid application URL.")


def _local_name(element):
    return (element.tagName or "").rsplit(":", 1)[-1]


def _namespace_uri(element):
    name = element.tagName or ""
    if ":" in name:
        prefix = name.split(":", 1)[0]
        attr = "xmlns:" + prefix
    else:
        prefix = ""
        attr = "xmlns"
    node = element
    while node is not None and getattr(node, "nodeType", None) == Node.ELEMENT_NODE:
        if node.hasAttribute(attr):
            return node.getAttribute(attr)
        node = node.parentNode
    if prefix == "xml":
        return "http://www.w3.org/XML/1998/namespace"
    return ""


def _word_attr(element, local):
    attrs = element.attributes
    if attrs is None:
        return None
    for index in range(attrs.length):
        attr = attrs.item(index)
        name = attr.name or ""
        if name == local or name.endswith(":" + local):
            return attr.value
    return None


def _rpr_hidden_state(rpr):
    if rpr is None:
        return None
    state = None
    for prop in rpr.childNodes:
        if prop.nodeType != Node.ELEMENT_NODE:
            continue
        if _namespace_uri(prop) != W_NS or _local_name(prop) not in _HIDDEN_PROPS:
            continue
        value = _word_attr(prop, "val")
        if value is None or value.strip().lower() not in ("0", "false", "off"):
            return True
        state = False
    return state


def _style_hidden_state(style_id, styles):
    seen = set()
    current = style_id
    while current and current not in seen:
        seen.add(current)
        entry = styles.get(current)
        if entry is None:
            return None
        hidden, based_on = entry
        if hidden is not None:
            return hidden
        current = based_on
    return None


def _run_properties(run):
    for child in run.childNodes:
        if child.nodeType != Node.ELEMENT_NODE:
            continue
        if _namespace_uri(child) == W_NS and _local_name(child) == "rPr":
            return child
    return None


def _run_style_id(rpr):
    if rpr is None:
        return None
    for prop in rpr.childNodes:
        if prop.nodeType != Node.ELEMENT_NODE:
            continue
        if _namespace_uri(prop) == W_NS and _local_name(prop) == "rStyle":
            return _word_attr(prop, "val")
    return None


def _run_is_hidden(run, styles=None, paragraph_hidden=False):
    rpr = _run_properties(run)
    direct = _rpr_hidden_state(rpr)
    if direct is not None:
        return direct
    if styles:
        style_id = _run_style_id(rpr)
        if style_id:
            state = _style_hidden_state(style_id, styles)
            if state is not None:
                return state
    return bool(paragraph_hidden)


def _paragraph_style_hidden(paragraph, styles):
    if not styles:
        return False
    for child in paragraph.childNodes:
        if child.nodeType != Node.ELEMENT_NODE:
            continue
        if _namespace_uri(child) != W_NS or _local_name(child) != "pPr":
            continue
        for prop in child.childNodes:
            if prop.nodeType != Node.ELEMENT_NODE:
                continue
            if _namespace_uri(prop) == W_NS and _local_name(prop) == "pStyle":
                style_id = _word_attr(prop, "val")
                return bool(_style_hidden_state(style_id, styles))
        break
    return False


def _walk_elements(node):
    for child in node.childNodes:
        if child.nodeType == Node.ELEMENT_NODE:
            yield child
            yield from _walk_elements(child)


def _parse_styles(entries):
    raw = None
    for info, data in entries:
        if info.filename == "word/styles.xml":
            raw = data
            break
    if raw is None:
        return {}
    if b"<!DOCTYPE" in raw.upper():
        raise ValueError("Unsupported document format.")
    try:
        root = minidom.parseString(raw)
    except (ExpatError, ValueError):
        raise ValueError("Cannot parse resume styles.") from None
    styles = {}
    for element in _walk_elements(root):
        if _namespace_uri(element) != W_NS or _local_name(element) != "style":
            continue
        style_id = _word_attr(element, "styleId")
        if not style_id:
            continue
        rpr = None
        based_on = None
        for child in element.childNodes:
            if child.nodeType != Node.ELEMENT_NODE:
                continue
            if _namespace_uri(child) != W_NS:
                continue
            local = _local_name(child)
            if local == "rPr" and rpr is None:
                rpr = child
            elif local == "basedOn":
                based_on = _word_attr(child, "val")
        styles[style_id] = (_rpr_hidden_state(rpr), based_on)
    return styles


def _t_text(element):
    parts = []
    for child in element.childNodes:
        if child.nodeType in (Node.TEXT_NODE, Node.CDATA_SECTION_NODE):
            parts.append(child.data or "")
        elif child.nodeType == Node.ELEMENT_NODE:
            raise ValueError("Unsupported resume structure.")
    return "".join(parts)


def _collect_events(paragraph, field_state, styles=None):
    events = []
    paragraph_hidden = _paragraph_style_hidden(paragraph, styles)

    def visit(element, in_link, in_simple, run_hidden):
        is_word = _namespace_uri(element) == W_NS
        local = _local_name(element)
        if is_word and local == "r":
            run_hidden = _run_is_hidden(element, styles, paragraph_hidden)
        if is_word and local == "fldChar":
            kind = _word_attr(element, "fldCharType")
            if kind == "begin":
                field_state["depth"] += 1
            elif kind == "end" and field_state["depth"] > 0:
                field_state["depth"] -= 1
        link_context = in_link or (is_word and local == "hyperlink")
        simple_context = in_simple or (is_word and local == "fldSimple")
        protected = field_state["depth"] > 0 or link_context or simple_context
        if is_word and local in ("t", "tab", "br", "cr"):
            if local == "t":
                events.append(("t", element, protected, run_hidden))
            else:
                is_protected = protected
                if local == "br" and (_word_attr(element, "type") or "").lower() in ("page", "column"):
                    is_protected = True
                events.append(("s", element, is_protected, run_hidden))
            return
        for child in element.childNodes:
            if child.nodeType == Node.ELEMENT_NODE:
                visit(child, link_context, simple_context, run_hidden)

    for child in paragraph.childNodes:
        if child.nodeType == Node.ELEMENT_NODE:
            visit(child, False, False, False)
    return events


def _build_paragraph(paragraph, field_state, styles=None):
    events = _collect_events(paragraph, field_state, styles)
    raw_chars = []
    owners = []
    for kind, element, protected, hidden in events:
        if kind == "t":
            text = _t_text(element)
            for index, ch in enumerate(text):
                raw_chars.append(ch)
                owners.append(("t", element, index, protected, hidden))
        else:
            raw_chars.append(" ")
            owners.append(("s", element, None, protected, hidden))
    raw = "".join(raw_chars)
    norm_chars = []
    norm_map = []
    previous_end = None
    for match in re.finditer(r"\S+", raw):
        if previous_end is not None:
            norm_chars.append(" ")
            norm_map.append(previous_end)
        for raw_index in range(match.start(), match.end()):
            norm_chars.append(raw[raw_index])
            norm_map.append(raw_index)
        previous_end = match.end()
    return {
        "line": "".join(norm_chars),
        "norm_map": norm_map,
        "owners": owners,
        "edits": [],
    }


def _document_paragraph_data(root, styles=None):
    entries = []
    lines = []
    offset = 0
    field_state = {"depth": 0}
    for element in _walk_elements(root):
        if _namespace_uri(element) != W_NS or _local_name(element) != "p":
            continue
        data = _build_paragraph(element, field_state, styles)
        line = data["line"]
        if not line:
            continue
        data["start"] = offset
        offset += len(line) + 1
        entries.append(data)
        lines.append(line)
    return entries, "\n".join(lines)


def _prepare_numbered_edits(raw_edits, entries):
    seen_ids = set()
    for item in raw_edits:
        if not isinstance(item, dict):
            raise ValueError("Invalid edit format.")
        original_id = item.get("original_id")
        if not isinstance(original_id, str):
            raise ValueError("Invalid paragraph ID.")
        match = _NUMBERED_EDIT_ID.fullmatch(original_id)
        if match is None:
            raise ValueError("Invalid paragraph ID.")
        number = int(match.group(1))
        if number > len(entries):
            raise ValueError("Paragraph ID out of range.")
        if original_id in seen_ids:
            raise ValueError("Duplicate paragraph ID.")
        seen_ids.add(original_id)
        replacement = item.get("replacement")
        if not isinstance(replacement, str):
            raise ValueError("Invalid edit field.")
        if not replacement.strip():
            raise ValueError("Replacement text is empty.")
        if not _valid_xml_text(replacement):
            raise ValueError("Replacement contains unsupported control characters.")
        if "\n" in replacement or "\r" in replacement:
            raise ValueError("Replacement cannot span paragraphs.")
        target = entries[number - 1]
        line_start = target["start"]
        line_end = line_start + len(target["line"])
        norm_map = target["norm_map"]
        owners = target["owners"]
        if len(norm_map) != line_end - line_start:
            raise ValueError("Cannot locate the paragraph safely.")
        raw_start = norm_map[0]
        raw_end = norm_map[line_end - line_start - 1] + 1
        if (raw_start >= raw_end or raw_start < 0 or raw_end > len(owners)
                or owners[raw_start][0] != "t" or owners[raw_end - 1][0] != "t"):
            raise ValueError("Cannot locate the paragraph safely.")
        for _kind, _node, _offset, protected, hidden in owners:
            if protected:
                raise ValueError("Paragraph contains fields or links. Edit blocked.")
            if hidden:
                raise ValueError("Paragraph contains hidden text. Edit blocked.")
        target["edits"].append({
            "raw_start": raw_start,
            "raw_end": raw_end,
            "replacement": replacement,
        })


def _prepare_edits(draft, entries, full):
    raw_edits = draft.get("edits")
    if not isinstance(raw_edits, list):
        raise ValueError("Invalid edit list.")
    if any(isinstance(item, dict) and "original_id" in item for item in raw_edits):
        _prepare_numbered_edits(raw_edits, entries)
        return
    spans = []
    for item in raw_edits:
        if not isinstance(item, dict):
            raise ValueError("Invalid edit format.")
        original = item.get("original")
        replacement = item.get("replacement")
        if not isinstance(original, str) or not isinstance(replacement, str):
            raise ValueError("Invalid edit field.")
        if not original.strip():
            raise ValueError("Original text is empty.")
        if not replacement.strip():
            raise ValueError("Replacement text is empty.")
        if not _valid_xml_text(replacement):
            raise ValueError("Replacement contains unsupported control characters.")
        if "\n" in original or "\r" in original:
            raise ValueError("Edit cannot span paragraphs.")
        normalized_original = " ".join(original.split())
        if not normalized_original:
            raise ValueError("Original text is empty.")
        start = full.find(normalized_original)
        if start < 0:
            raise ValueError("Text not found in the original resume.")
        if full.find(normalized_original, start + 1) != -1:
            raise ValueError("Text occurs more than once. Cannot apply the edit safely.")
        end = start + len(normalized_original)
        for other_start, other_end in spans:
            if start < other_end and other_start < end:
                raise ValueError("Edits overlap.")
        spans.append((start, end))
        target = None
        for entry in entries:
            line_start = entry["start"]
            line_end = line_start + len(entry["line"])
            if line_start <= start and end <= line_end:
                target = entry
                break
        if target is None:
            raise ValueError("Text crosses paragraphs or cannot be located.")
        local_start = start - target["start"]
        local_end = end - target["start"]
        norm_map = target["norm_map"]
        raw_start = norm_map[local_start]
        raw_end = norm_map[local_end - 1] + 1
        owners = target["owners"]
        if raw_start >= raw_end or raw_start < 0 or raw_end > len(owners):
            raise ValueError("Cannot locate text safely.")
        if owners[raw_start][0] != "t" or owners[raw_end - 1][0] != "t":
            raise ValueError("Cannot locate text safely.")
        for index in range(raw_start, raw_end):
            if owners[index][3]:
                raise ValueError("Text contains fields or links. Edit blocked.")
            if owners[index][4]:
                raise ValueError("Text contains hidden content. Edit blocked.")
        target["edits"].append({
            "raw_start": raw_start,
            "raw_end": raw_end,
            "replacement": replacement,
        })


def _node_text(node):
    parts = []
    for child in node.childNodes:
        if child.nodeType in (Node.TEXT_NODE, Node.CDATA_SECTION_NODE):
            parts.append(child.data or "")
    return "".join(parts)


def _set_node_text(node, text):
    while node.firstChild is not None:
        node.removeChild(node.firstChild)
    if text:
        node.appendChild(node.ownerDocument.createTextNode(text))
        if (text[:1].isspace() or text[-1:].isspace() or "  " in text
                or "\t" in text or "\n" in text or "\r" in text):
            node.setAttribute("xml:space", "preserve")


def _apply_edits(entry):
    edits = sorted(entry["edits"], key=lambda item: item["raw_start"], reverse=True)
    owners = entry["owners"]
    for edit in edits:
        raw_start = edit["raw_start"]
        raw_end = edit["raw_end"]
        replacement = edit["replacement"]
        first = owners[raw_start]
        last = owners[raw_end - 1]
        first_node, first_offset = first[1], first[2]
        last_node, last_offset = last[1], last[2]
        space_nodes = []
        seen_spaces = set()
        for index in range(raw_start, raw_end):
            kind, node, _offset, _protected, _hidden = owners[index]
            if kind == "s" and id(node) not in seen_spaces:
                seen_spaces.add(id(node))
                space_nodes.append(node)
        if first_node is last_node:
            text = _node_text(first_node)
            _set_node_text(first_node, text[:first_offset] + replacement + text[last_offset + 1:])
        else:
            first_text = _node_text(first_node)
            _set_node_text(first_node, first_text[:first_offset] + replacement)
            last_text = _node_text(last_node)
            _set_node_text(last_node, last_text[last_offset + 1:])
            for index in range(raw_start, raw_end):
                kind, node, _offset, _protected, _hidden = owners[index]
                if kind == "t" and node is not first_node and node is not last_node:
                    _set_node_text(node, "")
        for node in space_nodes:
            parent = node.parentNode
            if parent is not None:
                parent.removeChild(node)


def _text_from_document_xml(xml_bytes):
    root = ElementTree.fromstring(xml_bytes)
    lines = []
    for paragraph in root.iter(W_TAG + "p"):
        parts = []
        for element in paragraph.iter():
            if element.tag == W_TAG + "t":
                parts.append(element.text or "")
            elif element.tag in (W_TAG + "tab", W_TAG + "br", W_TAG + "cr"):
                parts.append(" ")
        line = " ".join("".join(parts).split())
        if line:
            lines.append(line)
    return "\n".join(lines).strip()


def _load_source(source):
    if not isinstance(source, (str, os.PathLike)):
        raise ValueError("Invalid resume path.")
    source_path = Path(source)
    if source_path.suffix.lower() != ".docx":
        raise ValueError("Resume must be a DOCX file.")
    try:
        if not source_path.is_file():
            raise ValueError("Resume DOCX not found.")
    except OSError:
        raise ValueError("Cannot read resume DOCX.") from None
    try:
        with zipfile.ZipFile(source_path, "r") as archive:
            infos = archive.infolist()
            if sum(info.file_size for info in infos) > _MAX_DOCX_TOTAL_BYTES:
                raise ValueError("Resume DOCX exceeds the size limit.")
            names = [info.filename for info in infos]
            if names.count("word/document.xml") != 1:
                raise ValueError("DOCX must have exactly one main document part.")
            entries = []
            for info in infos:
                entries.append((info, archive.read(info)))
    except ValueError:
        raise
    except (OSError, zipfile.BadZipFile, KeyError, RuntimeError):
        raise ValueError("Cannot read resume DOCX.") from None
    try:
        source_text = job_fit.resume_text(source_path)
    except ValueError:
        raise
    except OSError:
        raise ValueError("Cannot read resume DOCX.") from None
    raw_xml = next(data for info, data in entries if info.filename == "word/document.xml")
    if b"<!DOCTYPE" in raw_xml.upper():
        raise ValueError("Unsupported document format.")
    styles = _parse_styles(entries)
    try:
        document = minidom.parseString(raw_xml)
    except (ExpatError, ValueError):
        raise ValueError("Cannot parse resume XML.") from None
    entries_data, full_text = _document_paragraph_data(document, styles)
    if full_text.strip() != source_text:
        raise ValueError("Cannot locate edits safely in this resume.")
    return source_text, entries, document, entries_data, full_text


def _build_resume_package(entries, new_document_xml):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for info, data in entries:
            if info.filename == "word/document.xml":
                data = new_document_xml
            target = zipfile.ZipInfo(info.filename, date_time=info.date_time)
            if info.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                target.compress_type = info.compress_type
            else:
                target.compress_type = zipfile.ZIP_DEFLATED
            target.external_attr = info.external_attr
            target.internal_attr = info.internal_attr
            target.create_system = info.create_system
            archive.writestr(target, data, compress_type=target.compress_type)
    return buffer.getvalue()


def _prepare_resume(source, draft):
    source_text, entries, document, entries_data, full_text = _load_source(source)
    tailored = draft.get("tailored_resume")
    if not isinstance(tailored, str) or not tailored.strip():
        raise ValueError("No valid revised resume returned.")
    _prepare_edits(draft, entries_data, full_text)
    has_edits = False
    for entry in entries_data:
        if entry["edits"]:
            has_edits = True
            _apply_edits(entry)
    if has_edits:
        try:
            modified_xml = document.toxml(encoding="utf-8")
        except (UnicodeError, ValueError):
            raise ValueError("Cannot preserve the original layout.") from None
    else:
        modified_xml = next(
            data for info, data in entries if info.filename == "word/document.xml"
        )
    try:
        output_text = _text_from_document_xml(modified_xml)
    except (ElementTree.ParseError, ValueError):
        raise ValueError("Invalid generated resume structure.") from None
    if output_text != _normalize_text(tailored):
        raise ValueError("Export blocked. Edited resume does not match normalized tailored_resume.")
    return _build_resume_package(entries, modified_xml)


def _cover_letter_paragraphs(cover_letter):
    if not isinstance(cover_letter, str):
        raise ValueError("Invalid cover letter field.")
    words = cover_letter.split()
    if not 1 <= len(words) < 300:
        raise ValueError("Cover letter must contain 1–299 words.")
    if not _valid_xml_text(cover_letter):
        raise ValueError("Cover letter contains unsupported control characters.")
    text = cover_letter.replace("\r\n", "\n").replace("\r", "\n")
    paragraphs = []
    for raw_line in text.split("\n"):
        line = " ".join(raw_line.split())
        if line:
            paragraphs.append(line)
    if not paragraphs:
        raise ValueError("Cover letter cannot be empty.")
    return paragraphs


def _cover_letter_package(paragraphs):
    run_properties = (
        '<w:rPr><w:rFonts w:ascii="Times New Roman" w:hAnsi="Times New Roman" '
        'w:eastAsia="Times New Roman" w:cs="Times New Roman"/>'
        '<w:sz w:val="22"/><w:szCs w:val="22"/></w:rPr>'
    )
    body_parts = []
    for paragraph in paragraphs:
        body_parts.append(
            '<w:p><w:pPr><w:spacing w:after="200" w:line="276" w:lineRule="auto"/></w:pPr>'
            "<w:r>" + run_properties + '<w:t xml:space="preserve">'
            + _escape_xml(paragraph) + "</w:t></w:r></w:p>"
        )
    document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        f'<w:document xmlns:w="{W_NS}"><w:body>'
        + "".join(body_parts)
        + '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/>'
        '<w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" '
        'w:header="720" w:footer="720" w:gutter="0"/></w:sectPr>'
        "</w:body></w:document>"
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        '<Override PartName="/word/styles.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
        "</Types>"
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="word/document.xml"/></Relationships>'
    )
    document_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" '
        'Target="styles.xml"/></Relationships>'
    )
    styles = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        f'<w:styles xmlns:w="{W_NS}"><w:docDefaults><w:rPrDefault><w:rPr>'
        '<w:rFonts w:ascii="Times New Roman" w:hAnsi="Times New Roman" '
        'w:eastAsia="Times New Roman" w:cs="Times New Roman"/>'
        '<w:sz w:val="22"/><w:szCs w:val="22"/></w:rPr></w:rPrDefault>'
        '<w:pPrDefault><w:pPr><w:spacing w:after="200" w:line="276" w:lineRule="auto"/>'
        '</w:pPr></w:pPrDefault></w:docDefaults>'
        '<w:style w:type="paragraph" w:default="1" w:styleId="Normal">'
        '<w:name w:val="Normal"/><w:qFormat/><w:rPr>'
        '<w:rFonts w:ascii="Times New Roman" w:hAnsi="Times New Roman" '
        'w:eastAsia="Times New Roman" w:cs="Times New Roman"/>'
        '<w:sz w:val="22"/><w:szCs w:val="22"/></w:rPr></w:style></w:styles>'
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", content_types)
        archive.writestr("_rels/.rels", root_rels)
        archive.writestr("word/document.xml", document_xml)
        archive.writestr("word/styles.xml", styles)
        archive.writestr("word/_rels/document.xml.rels", document_rels)
    return buffer.getvalue()


def _write_new_file(path, data, created_files):
    with open(path, "xb") as handle:
        created_files.append(path)
        handle.write(data)


def _validate_group_name(base_name):
    if not isinstance(base_name, str) or not base_name:
        raise ValueError("Invalid job folder name.")
    if base_name in (".", "..") or base_name.endswith((" ", ".")):
        raise ValueError("Invalid job folder name.")
    if any(ch in base_name for ch in '<>:"/\\|?*') or any(
        ord(ch) < 32 or ord(ch) == 127 for ch in base_name
    ):
        raise ValueError("Invalid job folder name.")


def _stat_is_link(info):
    if stat.S_ISLNK(info.st_mode):
        return True
    attrs = getattr(info, "st_file_attributes", 0)
    return bool(attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def _group_has_collision(folder, payloads):
    for filename, _data in payloads:
        try:
            os.lstat(folder / filename)
        except FileNotFoundError:
            continue
        except OSError:
            raise ValueError("Cannot inspect job folder.") from None
        return True
    return False


def _numbered_filename(filename, index):
    if index == 0:
        return filename
    stem, dot, extension = filename.rpartition(".")
    if dot and stem and extension:
        return f"{stem} ({index}).{extension}"
    return f"{filename} ({index})"


def _cleanup_created_files(files):
    for path in reversed(files):
        try:
            os.unlink(path)
        except OSError:
            pass


def _remove_created_folder(folder):
    try:
        os.rmdir(folder)
    except OSError:
        pass


def _create_material_group(output_dir, base_name, payloads, written_files=None):
    """Reuse the fixed job folder and write the next collision-free file group."""
    folder = output_dir / base_name
    created_folder = False
    try:
        state = os.lstat(folder)
    except FileNotFoundError:
        state = None
    except OSError:
        raise ValueError("Cannot inspect job folder.") from None
    if state is not None:
        if _stat_is_link(state) or not stat.S_ISDIR(state.st_mode):
            raise ValueError("Export blocked. Job folder must be a regular directory.")
    else:
        try:
            os.mkdir(folder)
        except FileExistsError:
            try:
                state = os.lstat(folder)
            except OSError:
                raise ValueError("Cannot inspect job folder.") from None
            if _stat_is_link(state) or not stat.S_ISDIR(state.st_mode):
                raise ValueError("Export blocked. Job folder must be a regular directory.")
        except OSError:
            raise ValueError("Cannot create job folder.") from None
        else:
            created_folder = True

    try:
        index = 0
        while True:
            if index > 100000:
                raise ValueError("Too many files with this name.")
            indexed_payloads = tuple(
                (_numbered_filename(filename, index), data)
                for filename, data in payloads
            )
            if _group_has_collision(folder, indexed_payloads):
                index += 1
                continue
            created_files = []
            race = False
            try:
                for filename, data in indexed_payloads:
                    target = folder / filename
                    try:
                        _write_new_file(target, data, created_files)
                    except FileExistsError:
                        race = True
                        break
            except BaseException:
                _cleanup_created_files(created_files)
                raise
            if race:
                _cleanup_created_files(created_files)
                index += 1
                continue
            if written_files is not None:
                written_files.clear()
                written_files.extend(
                    folder / filename for filename, _ in indexed_payloads
                )
            return folder
    except BaseException:
        if created_folder:
            _remove_created_folder(folder)
        raise


def export_application(source, job, draft, output_dir, written_files=None):
    """Write resume, cover letter and link into the fixed job folder safely."""
    if not isinstance(job, dict):
        raise ValueError("Invalid job record.")
    if not isinstance(draft, dict):
        raise ValueError("Invalid model result.")
    if not isinstance(output_dir, (str, os.PathLike)):
        raise ValueError("Invalid output folder.")
    output_path = Path(output_dir)
    if output_path.exists() and not output_path.is_dir():
        raise ValueError("Output path is not a directory.")

    base_name = _folder_name(job)
    _validate_group_name(base_name)

    material_kind = draft.get("material_kind")
    if material_kind is not None and material_kind not in ("resume", "cover"):
        raise ValueError("Expected resume or cover.")

    if material_kind == "resume":
        payloads = (
            ("username_resume.docx", _prepare_resume(source, draft)),
        )
    elif material_kind == "cover":
        payloads = (
            ("username_coverletter.docx", _prepare_resume(source, draft)),
        )
    else:
        resume_data = _prepare_resume(source, draft)
        cover_paragraphs = _cover_letter_paragraphs(draft.get("cover_letter"))
        cover_data = _cover_letter_package(cover_paragraphs)
        payloads = (
            ("username_resume.docx", resume_data),
            ("username_coverletter.docx", cover_data),
        )
    apply_url = _choose_apply_url(job)
    application_data = (apply_url + "\n").encode("utf-8")
    payloads = payloads + (("application.txt", application_data),)

    created_output = False
    if not output_path.exists():
        try:
            output_path.mkdir(parents=True)
        except OSError:
            raise ValueError("Cannot create output folder.") from None
        created_output = True

    try:
        folder = _create_material_group(
            output_path,
            base_name,
            payloads,
            written_files=written_files,
        )
    except BaseException:
        if created_output:
            try:
                output_path.rmdir()
            except OSError:
                pass
        raise
    try:
        material_paths.remember_folder(job, folder)
    except Exception:
        pass
    return folder
