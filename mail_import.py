"""Offline job alert parsing.

Parse local .eml bytes without network, link or mailbox access.
Rules use synthetic LinkedIn, SEEK and Indeed examples. 
Other formats may produce incomplete or incorrect records. See HANDOFF.
"""

from __future__ import annotations

import re
from core import areas
from email import message_from_bytes, policy
from html.parser import HTMLParser

KNOWN_SOURCES = ("linkedin", "seek", "indeed")
_SITE_IMPORT_ERRORS = []


def _optional_import_site(name, source):
    """Load adapters independently to isolate errors."""
    try:
        return __import__(name)
    except Exception:
        _SITE_IMPORT_ERRORS.append(source)
        return None


mail_linkedin = _optional_import_site("mail_linkedin", "linkedin")
mail_seek = _optional_import_site("mail_seek", "seek")
mail_indeed = _optional_import_site("mail_indeed", "indeed")
_SITE_MODULES = tuple(
    module for module in (mail_linkedin, mail_seek, mail_indeed) if module is not None
)

URL_RE = re.compile(r"https?://\S+", re.I)
FOOTER_RE = re.compile(
    r"unsubscribe|you are receiving|privacy policy|manage (?:your )?(?:job )?alerts|"
    r"terms of (?:use|service)|copyright|this email was sent|view all jobs|see all jobs|"
    r"update your preferences|no longer wish|was this email useful",
    re.I,
)
LABEL_RE = re.compile(
    r"^(?:(?:view|see|open)\s+(?:this\s+)?jobs?|apply(?:\s+now)?|easy\s+apply|"
    r"easily\s+apply|job\s+details|details|save(?:d)?|learn\s+more|show\s+more|"
    r"see\s+more|new)$",
    re.I,
)
JD_MARKER_RE = re.compile(
    r"^(?:job\s+description|description|job\s+details|about\s+the\s+role|"
    r"role\s+description|jd)\s*[:\-–]?\s*(.*)$",
    re.I,
)
APPLY_LINE_RE = re.compile(
    r"^\s*(?:apply(?:\s+here|\s+now|\s+at)?|application\s+link)\s*[:\-]?\s*(https?://\S+)",
    re.I,
)
NOISE_RE = re.compile(
    r"^(?:new\s+jobs?\s+for\s+you|jobs?\s+for\s+you|recommended\s+(?:jobs|for\s+you)|"
    r"based\s+on\s+your\s+(?:profile|search)|top\s+job\s+picks|job\s+alert|"
    r"actively\s+recruiting|be\s+an\s+early\s+applicant|full[-\s]?time|part[-\s]?time|"
    r"contract|casual|permanent|temporary|salary.*|\$.*|posted\s+.*\s+ago|"
    r"\d+\s+(?:hour|day|week)s?\s+ago|show\s+more|see\s+more)$",
    re.I,
)
CARD_BADGE = re.compile(
    r"(?:\d[\d,]*\+?\s+(?:connections?|(?:(?:school|company|university)\s+)?"
    r"(?:alum|alums|alumni|alumnae?|alumnus|alunmi))(?:\s+(?:work|works) here)?"
    r"|fast[- ]growing|this company is actively hiring|actively hiring|promoted(?: by hirer)?"
    r"|apply with (?:your )?resume (?:&|and) profile|(?:a|au|us|ca)?\$\s*\d[\d,.]*[km]?"
    r"(?:\s*[-–—]\s*(?:(?:a|au|us|ca)?\$)?\s*\d[\d,.]*[km]?)?"
    r"(?:\s*(?:/|per)\s*(?:year|yr|hour|hr|month|annum))?)",
    re.I,
)
SALARY_RE = re.compile(r"\$\s?\d|per\s+(?:hour|year|annum)|a\s+year|a\s+hour", re.I)
_CITY_RE = re.compile(
    r"\b(?:melbourne|sydney|brisbane|perth|adelaide|canberra|hobart|darwin|geelong)\b",
    re.I,
)
_STATE_RE = re.compile(
    r"\b(?:vic|nsw|qld|wa|sa|tas|act|nt|victoria|new south wales|queensland|"
    r"western australia|south australia|tasmania|northern territory|"
    r"australian capital territory)\b",
    re.I,
)
_COMPANY_WORD_RE = re.compile(
    r"\b(?:pty|ltd|limited|inc|corp|corporation|company|technologies|solutions|"
    r"consulting|group|services|partners|holdings)\b",
    re.I,
)


class ParseResult(list):
    """List of job records with diagnostics."""

    def __init__(self, records=(), diagnostics=None):
        super().__init__(records)
        self.diagnostics = list(diagnostics or [])

    def add(self, code, message, **extra):
        item = {"code": code, "message": message}
        item.update(extra)
        self.diagnostics.append(item)


def _clean_line(value):
    if value is None:
        return ""
    return re.sub(r"\s+", " ", str(value)).strip()


def _clean_url(url):
    return _clean_line(url).rstrip(".,);]\"'")


def _host_matches(host, domain):
    """Match exact domains or subdomain boundaries."""
    return host == domain or host.endswith("." + domain)


def _extract_job_ref(url, result=None):
    raw = _clean_url(url)
    if not raw:
        return None
    for module in _SITE_MODULES:
        try:
            ref = module.extract_job_ref(raw)
        except Exception:
            _note_site_error(result, getattr(module, "SOURCE", module.__name__))
            continue
        if ref is not None:
            return ref
    return None


def _note_site_error(result, source):
    if result is None:
        return
    for item in result.diagnostics:
        if item.get("code") == "site_error" and item.get("source") == source:
            return
    result.add(
        "site_error",
        "Source parser failed. Skipped",
        source=source,
    )


def _site_module_for(platform):
    for module in _SITE_MODULES:
        if getattr(module, "SOURCE", None) == platform:
            return module
    return None


def _parse_site_card(
    platform, url, source_id, title, header, details, apply_links, declared, result,
    kind="plain",
):
    module = _site_module_for(platform)
    if module is None:
        return _build_record(
            url, platform, source_id, title, header, details,
            apply_links, declared, result,
        )
    context = {
        "url": url,
        "source_id": source_id,
        "title": title,
        "header": header,
        "details": details,
        "apply_links": apply_links,
        "declared": declared,
        "result": result,
        "build_record": _build_record,
        "kind": kind,
    }
    try:
        return module.parse_eml(context=context)
    except Exception:
        _note_site_error(result, platform)
        return None


def _parse_eml_parts(message, declared, result):
    parsed = []
    for part in message.walk():
        if part.is_multipart():
            continue
        if (part.get_content_disposition() or "").casefold() == "attachment":
            continue
        content_type = (part.get_content_type() or "").casefold()
        if content_type not in ("text/plain", "text/html"):
            continue
        try:
            body = part.get_content()
        except (LookupError, UnicodeDecodeError, KeyError):
            continue
        if not isinstance(body, str):
            try:
                body = body.decode("utf-8", "replace")
            except Exception:
                continue
        if content_type == "text/plain":
            parsed.extend(_parse_plain(body, declared, result))
        else:
            parsed.extend(_parse_html(body, declared, result))
    return parsed


def parse_eml(raw, source):
    """Parse local email bytes into JPH-01 jobs."""
    result = ParseResult()
    for site in _SITE_IMPORT_ERRORS:
        _note_site_error(result, site)
    if isinstance(raw, str):
        raw = raw.encode("utf-8")
    if not isinstance(raw, (bytes, bytearray)):
        raise TypeError("raw must be bytes")
    declared = _clean_line(source).casefold()
    if declared not in KNOWN_SOURCES and declared != "auto":
        result.add(
            "unsupported_source",
            "Unknown source. Using link domain",
            source=declared,
        )
    try:
        message = message_from_bytes(bytes(raw), policy=policy.default)
    except Exception:
        result.add("invalid_email", "Cannot parse email data")
        return result
    parsed = _parse_eml_parts(message, declared, result)
    records = []
    seen = {}
    ranked = {}
    for item in parsed:
        # A named link and its own company/location line outweigh inferred
        # information from the plain alternative, regardless of MIME order.
        linked = item.pop("_linked_title", False)
        if is_recommendation_heading(item["title"]):
            continue
        key = (item["source"], item["source_id"])
        if key in seen:
            # The same LinkedIn card occurs in plain text, a logo and a title
            # anchor. Keep the strongest company/location pair as a unit.
            saved = seen[key]
            def quality(rec):
                loc = rec["location"]
                return (bool(loc and rec["company"]), bool(_STATE_RE.search(loc)),
                        bool(loc), bool(rec["company"]), len(loc))
            better = (bool(linked and item["company"] and item["location"]),quality(item)) > (
                    bool(ranked[key] and saved["company"] and saved["location"]),quality(saved))
            if better:
                for field in ("company","location"):
                    if item[field]:
                        saved[field] = item[field]
            if item["title"] and ((linked and not ranked[key]) or (better and linked==ranked[key])):
                saved["title"] = item["title"]
            ranked[key] = linked or ranked[key]
            for field in ("title","jd","apply_url","easy_apply"):
                if not saved[field] and item[field]:
                    saved[field] = item[field]
            result.add(
                "duplicate_link",
                "Merged duplicate links in email",
                source=item["source"],
                source_id=item["source_id"],
            )
            continue
        seen[key] = item
        ranked[key] = linked
        records.append(item)
    result.diagnostics[:] = [
        d for d in result.diagnostics if d["code"] not in ("missing_jd","missing_title")
    ]
    for rec in records:
        for field in ("jd","title"):
            if not rec[field]:
                result.add("missing_"+field, "Complete from the posting JD" if field=="jd" else "Missing job title",
                           source=rec["source"],source_id=rec["source_id"])
    if not records:
        result.add("no_jobs", "No jobs found in email")
    return ParseResult(records, result.diagnostics)


def is_recommendation_heading(title):
    return bool(re.match(r"^jobs similar to\s+", title or "", re.I))


def _split_blocks(text):
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    normalized = re.sub(r"[ \t]+\n", "\n", normalized)
    normalized = re.sub(r"\n{3,}", "\n\n", normalized)
    return [block for block in re.split(r"\n\s*\n", normalized) if block.strip()]


def _block_has_job_url(block):
    return any(_extract_job_ref(url) is not None for url in URL_RE.findall(block))


def _merge_continuations(blocks):
    merged = []
    for block in blocks:
        stripped = block.strip()
        if not stripped:
            continue
        if merged and not _block_has_job_url(stripped):
            first = _clean_line(stripped.splitlines()[0])
            if JD_MARKER_RE.match(first):
                merged[-1] = merged[-1] + "\n\n" + stripped
                continue
        merged.append(stripped)
    return merged


def _is_label(line):
    return bool(LABEL_RE.match(_clean_line(line).rstrip("：: ")))


def _is_noise_line(line):
    line = _clean_line(line)
    if not line:
        return True
    if NOISE_RE.match(line):
        return True
    if CARD_BADGE.fullmatch(line):
        return True
    if re.match(r"^(?:(?:hi|hello|dear)\b[^,]{0,64},\s*)?.{1,100} is hiring for .+? role\.",line,re.I):
        return True
    if FOOTER_RE.search(line):
        return True
    if re.match(r"^(?:hi|hello|dear)\b[^.!?]{0,40}[,!:]\s*$", line, re.I):
        return True
    return line in {"-", "|", "·", "•"}


def _plain_title_details(lines):
    cleaned = []
    for line in lines:
        line = _clean_line(line)
        if not line or _is_noise_line(line):
            continue
        cleaned.append(line)
    title = ""
    index = 0
    for position, line in enumerate(cleaned):
        if JD_MARKER_RE.match(line):
            break
        if _is_label(line):
            continue
        title = line
        index = position + 1
        break
    return title, cleaned[index:]


def _describe_unrecognized(lines, result):
    joined = " ".join(_clean_line(line) for line in lines if _clean_line(line))
    if not joined or FOOTER_RE.search(joined):
        return
    meaningful = [line for line in lines if not _is_noise_line(line)]
    if not meaningful:
        return
    urls = [_clean_url(url) for url in URL_RE.findall(joined)]
    if urls:
        result.add(
            "unrecognized_link",
            "No supported posting links",
            url=urls[0][:200],
        )
        return
    if len(meaningful) >= 3:
        result.add(
            "unrecognized_block",
            "Some text could not be parsed as a job",
            excerpt=joined[:120],
        )


def _parse_plain(text, declared, result):
    records = []
    for block in _merge_continuations(_split_blocks(text)):
        lines = []
        job_links = []
        for raw_line in block.splitlines():
            line = _clean_line(raw_line)
            if not line:
                continue
            found = []
            for url in URL_RE.findall(line):
                cleaned = _clean_url(url)
                ref = _extract_job_ref(cleaned, result)
                if ref is not None:
                    found.append((cleaned, ref))
            if found:
                job_links.extend(found)
                remainder = _clean_line(URL_RE.sub(" ", line))
                if remainder:
                    lines.append(remainder)
            else:
                lines.append(line)
        if not job_links:
            _describe_unrecognized(lines, result)
            continue
        if len(job_links) > 1:
            result.add(
                "multiple_links_in_block",
                "Multiple links in one paragraph. Used first only",
                count=len(job_links),
            )
        url, (platform, source_id) = job_links[0]
        title, details = _plain_title_details(lines)
        record = _parse_site_card(
            platform, url, source_id, title, [], details, [], declared, result
        )
        if record is not None:
            records.append(record)
    return records


class _TokenHTMLParser(HTMLParser):
    BLOCK_TAGS = {
        "br", "td", "th", "p", "div", "tr", "table", "li", "ul", "ol",
        "h1", "h2", "h3", "h4", "h5", "h6", "section", "article",
        "header", "footer",
    }

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tokens = []
        self._buffer = []
        self._anchor_href = None
        self._anchor_text = []

    def _flush(self):
        line = _clean_line("".join(self._buffer))
        if line:
            self.tokens.append(("text", line, None, None, False))
        self._buffer = []

    def handle_starttag(self, tag, attrs):
        tag = tag.casefold()
        if tag == "a":
            href = ""
            for key, value in attrs:
                if key.casefold() == "href" and value:
                    href = value.strip()
            self._flush()
            self._anchor_href = href
            self._anchor_text = []
        elif tag in self.BLOCK_TAGS:
            self._flush()

    def handle_data(self, data):
        if self._anchor_href is not None:
            self._anchor_text.append(data)
        else:
            self._buffer.append(data)

    def handle_endtag(self, tag):
        tag = tag.casefold()
        if tag == "a" and self._anchor_href is not None:
            self._flush()
            anchor = _clean_line("".join(self._anchor_text))
            href = self._anchor_href
            if anchor:
                self.tokens.append(("text", anchor, None, None, True))
            if href:
                ref = _extract_job_ref(href)
                self.tokens.append(("link", href, ref is not None, anchor, False))
            self._anchor_href = None
            self._anchor_text = []
        elif tag in self.BLOCK_TAGS:
            self._flush()


def _last_title(tokens):
    for token in reversed(tokens):
        if token[0] != "text":
            continue
        line = _clean_line(token[1])
        if not line or _is_noise_line(line) or _is_label(line):
            continue
        if JD_MARKER_RE.match(line):
            continue
        return line
    return ""


def _header_lines(tokens):
    lines = []
    for token in tokens:
        if token[0] != "text" or token[4]:
            continue
        line = _clean_line(token[1])
        if line and not _is_noise_line(line):
            lines.append(line)
    return lines[-4:]


def _trim_footer(lines):
    trimmed = []
    for line in lines:
        line = _clean_line(line)
        if not line:
            continue
        if FOOTER_RE.search(line):
            break
        trimmed.append(line)
    return trimmed


def _parse_html(text, declared, result):
    parser = _TokenHTMLParser()
    try:
        parser.feed(text)
        parser.close()
    except Exception:
        pass
    tokens = parser.tokens
    link_refs = {}
    for index, token in enumerate(tokens):
        if token[0] != "link":
            continue
        ref = _extract_job_ref(token[1], result)
        if ref is not None:
            link_refs[index] = ref
    positions = sorted(link_refs)
    records = []
    for order, position in enumerate(positions):
        previous = positions[order - 1] if order else -1
        following = positions[order + 1] if order + 1 < len(positions) else len(tokens)
        pre_tokens = tokens[previous + 1:position]
        post_tokens = tokens[position + 1:following]
        anchor = tokens[position][3] or ""
        ref = link_refs[position]
        platform, source_id = ref
        module = _site_module_for(platform)
        prepare = getattr(module, "prepare_html_card", None) if module else None
        if prepare is not None:
            previous_ref = link_refs.get(previous) if order else None
            following_ref = link_refs.get(following) if order + 1 < len(positions) else None
            try:
                card = prepare(
                    anchor,
                    ref,
                    previous_ref,
                    following_ref,
                    pre_tokens,
                    _is_label,
                    _is_noise_line,
                    is_recommendation_heading,
                )
            except Exception:
                _note_site_error(result, platform)
                continue
            if card.get("skip"):
                continue
            pre_tokens = card.get("pre_tokens", pre_tokens)
            linked = bool(card.get("linked", False))
        else:
            linked = False
        title = anchor.strip()
        if not title or _is_label(title) or _is_noise_line(title):
            title = _last_title(pre_tokens)
        header = _header_lines(pre_tokens)
        detail_tokens = []
        for token in post_tokens:
            if token[0] != "text" or token[4]:
                continue
            detail_tokens.append(token[1])
        details = _trim_footer(detail_tokens)
        apply_links = [
            (token[3] or "", token[1])
            for token in post_tokens
            if token[0] == "link" and not token[2]
        ]
        url = tokens[position][1]
        record = _parse_site_card(
            platform, url, source_id, title, header, details,
            apply_links, declared, result, kind="html",
        )
        if record is not None:
            record["_linked_title"] = linked
            records.append(record)
    return records


def _split_company_location(line):
    for separator in (" · ", " • ", " | ", " – ", " — ", " - "):
        if separator not in line:
            continue
        left, right = line.split(separator, 1)
        right = right.strip()
        if left.strip() and _looks_like_location(right):
            return left.strip(), right
    match = re.match(r"^(.+?)\s+(?:at|@)\s+(.+)$", line, re.I)
    if match and _looks_like_location(match.group(2)):
        return match.group(1).strip(), match.group(2).strip()
    return None


def _looks_like_location(line):
    line = _clean_line(line)
    if not line:
        return False
    if line.title() in areas:
        return True
    if _COMPANY_WORD_RE.search(line):
        return False
    if _STATE_RE.search(line) or _CITY_RE.search(line):
        return True
    if re.search(r"\b\d{4}\b", line):
        return True
    if re.search(r"\b(?:remote|hybrid)\b", line, re.I) or line.casefold()=="australia":
        return True
    return False


def _looks_like_company(line):
    line = _clean_line(line)
    if not line or len(line) > 80:
        return False
    if line.endswith((".", "!", "?")):
        return False
    if SALARY_RE.search(line):
        return False
    if re.match(
        r"^(?:we|our|you|your|this|the|responsibilities|requirements|about|what)\b",
        line,
        re.I,
    ):
        return False
    return True


def _company_location(lines, title):
    informative = []
    for raw in lines:
        line = _clean_line(raw)
        if not line:
            continue
        if _is_noise_line(line) or _is_label(line) or JD_MARKER_RE.match(line):
            continue
        if title and line == title:
            continue
        if APPLY_LINE_RE.match(line):
            continue
        informative.append(line)
    company = ""
    location = ""
    for line in informative[:6]:
        if not company and not location:
            pair = _split_company_location(line)
            if pair is not None:
                company, location = pair
                continue
        if not location and _looks_like_location(line):
            location = line
            continue
        if not company and _looks_like_company(line):
            company = line
            continue
    return company, location


def _extract_jd(lines):
    for position, raw in enumerate(lines):
        line = _clean_line(raw)
        match = JD_MARKER_RE.match(line)
        if not match:
            continue
        remainder = match.group(1).strip()
        collected = [remainder] if remainder else []
        for item in lines[position + 1:]:
            item = _clean_line(item)
            if not item or _is_noise_line(item) or _is_label(item):
                continue
            collected.append(item)
        return "\n".join(collected).strip()
    return ""


def _detect_easy_apply(lines):
    return any(
        re.search(r"\beasy(?:\s+|-)?apply\b|\beasily apply\b", _clean_line(line), re.I)
        for line in lines
    )


def _extract_apply_url(lines, extra_links):
    for anchor, link in extra_links:
        anchor_text = _clean_line(anchor)
        if re.search(r"\bapply\b", anchor_text, re.I) and not re.search(
            r"easy", anchor_text, re.I
        ):
            cleaned = _clean_url(link)
            if cleaned:
                return cleaned
    for raw in lines:
        line = _clean_line(raw)
        match = APPLY_LINE_RE.search(line)
        if match:
            return _clean_url(match.group(1))
        if re.search(r"\bapply\b", line, re.I):
            for url in URL_RE.findall(line):
                cleaned = _clean_url(url)
                if _extract_job_ref(cleaned) is None:
                    return cleaned
    return ""


def _same_job(left, right):
    left_ref = _extract_job_ref(left)
    right_ref = _extract_job_ref(right)
    if left_ref is None or right_ref is None:
        return _clean_url(left).casefold() == _clean_url(right).casefold()
    return left_ref == right_ref


def _build_record(
    url, platform, source_id, title, header, details, apply_links, declared, result
):
    title = _clean_line(title)
    if _is_label(title) or _is_noise_line(title):
        title = ""
    if not title:
        result.add(
            "missing_title",
            "No title for posting link",
            source=platform,
            source_id=source_id,
        )
    if declared in KNOWN_SOURCES and declared != platform:
        result.add(
            "source_mismatch",
            "Source mismatch. Used link domain",
            declared=declared,
            detected=platform,
        )
    company, location = _company_location(details, title)
    if not company or not location:
        header_company, header_location = _company_location(header, title)
        company = company or header_company
        location = location or header_location
    jd = _extract_jd(details)
    easy_apply = _detect_easy_apply(header + details)
    apply_url = _extract_apply_url(header + details, apply_links)
    if easy_apply:
        if url:
            apply_url = _clean_url(url)
    elif apply_url and _same_job(apply_url, url):
        apply_url = ""
    if not jd:
        result.add(
            "missing_jd",
            "Incomplete description. Fill later",
            source=platform,
            source_id=source_id,
        )
    return {
        "source": platform,
        "source_id": source_id,
        "source_url": _clean_url(url),
        "apply_url": apply_url,
        "company": company,
        "title": title,
        "location": location,
        "company_address": "",
        "jd": jd,
        "easy_apply": easy_apply,
        "employer_job_id": "",
    }
