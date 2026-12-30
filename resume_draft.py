"""One- or two-call plain-text resume tailoring and cover-letter generation."""
import json
import os
import re
from pathlib import Path

import core
import job_fit

MAX_RULES_BYTES = 16 * 1024 * 1024
MAX_RULES_CHARS = 100000
MAX_EDITS = 200

_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_NEWLINE_RE = re.compile(r"\r\n|\r|\n")

_VALID_MATERIAL_KINDS = ("resume", "cover")


def _validate_kind(kind):
    if kind is None:
        return None
    if kind not in _VALID_MATERIAL_KINDS:
        raise ValueError("Expected resume or cover.")
    return kind


def _load_rules(rules_path):
    try:
        path = Path(rules_path)
        suffix = path.suffix.lower()
        if suffix in (".txt", ".md"):
            if path.stat().st_size > MAX_RULES_BYTES:
                raise ValueError("Rules file too large.")
            text = path.read_text(encoding="utf-8-sig")
            if not text.strip() or len(text) > MAX_RULES_CHARS:
                raise ValueError("Rules empty or too long.")
            return text.strip()
        if suffix == ".docx":
            try:
                return job_fit.resume_text(path)
            except ValueError:
                raise ValueError("Unreadable or invalid rules file.") from None
        raise ValueError("Choose UTF-8 TXT, Markdown or DOCX rules.")
    except ValueError:
        raise
    except (OSError, UnicodeError, TypeError):
        raise ValueError("Cannot read the rules file.") from None


def _replacement_issue(replacement):
    if not replacement.strip():
        return "Empty replacement"
    if _CONTROL_RE.search(replacement):
        return "Replacement contains control characters"
    return ""


def _edit_issue_summary(issues):
    return "; ".join(f"Edit {index}: {reason}" for index, reason in issues)


def _json_failure(stage, reason):
    prefix = f"{stage}: " if stage else ""
    return ValueError(
        f"{prefix} Invalid model JSON ({reason}), Nothing saved. Retry."
    )


def _extract_json_candidate(text):
    if not text.startswith("```"):
        return text
    lines = text.splitlines()
    if not lines or not re.fullmatch(
        r"```[ \t]*json[ \t]*", lines[0], re.IGNORECASE
    ):
        raise ValueError("Markdown Only one JSON code fence allowed")
    closings = [
        index
        for index in range(1, len(lines))
        if re.fullmatch(r"```[ \t]*", lines[index])
    ]
    if not closings:
        raise ValueError("Markdown Unclosed code fence. Output may be truncated")
    if len(closings) > 1:
        raise ValueError("Multiple Markdown fences. Only one JSON fence allowed")
    close = closings[0]
    if close != len(lines) - 1:
        raise ValueError("Markdown Unexpected text outside code fence")
    body = "\n".join(lines[1:close])
    if not body.strip(" \t\r\n"):
        raise ValueError("Markdown json Empty code fence")
    return body


def _strip_trailing_object_commas(text):
    parts = []
    in_string = False
    escaped = False
    last_significant = ""
    index = 0
    length = len(text)
    while index < length:
        char = text[index]
        if in_string:
            parts.append(char)
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
                last_significant = '"'
            index += 1
            continue
        if char == '"':
            in_string = True
            parts.append(char)
            index += 1
            continue
        if char == ",":
            next_index = index + 1
            while next_index < length and text[next_index] in " \t\r\n":
                next_index += 1
            if (
                next_index < length
                and text[next_index] == "}"
                and last_significant not in ("", "{", "[", ",", ":")
            ):
                index += 1
                continue
        parts.append(char)
        if char not in " \t\r\n":
            last_significant = char
        index += 1
    return "".join(parts)


def _json_is_incomplete(text):
    in_string = False
    escaped = False
    depth = 0
    for char in text:
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char in "{[":
            depth += 1
        elif char in "}]":
            depth -= 1
    return in_string or depth > 0


def _json_syntax_reason(text, error):
    where = f"line {error.lineno}, column {error.colno}"
    message = error.msg
    if message == "Extra data":
        tail = text[error.pos:].lstrip(" \t\r\n")
        if tail.startswith(("{", "[")):
            return f"Expected one JSON object, found Multiple values ({where})"
        return f"JSON Unexpected trailing text ({where})"
    if message.startswith("Unterminated string") or _json_is_incomplete(text):
        return f"JSON Truncated input ({where})"
    if message.startswith("Invalid \\escape"):
        return f"Invalid string escape ({where})"
    if "Invalid control character" in message:
        return f"Unescaped control character ({where})"
    if message.startswith("Invalid \\u"):
        return f"Unicode Invalid escape ({where})"
    if "Expecting property name" in message:
        return f"Invalid property name ({where})"
    if "Expecting ':'" in message:
        return f"Missing colon ({where})"
    if "Expecting ','" in message:
        return f"Missing comma or closing delimiter ({where})"
    if "Expecting value" in message:
        return f"Missing JSON value ({where})"
    return f"JSON Invalid syntax ({where})"


def _ask_json(ask, system, user, stage=""):
    try:
        raw = ask(system, user)
    except core.ApiError:
        raise
    except Exception:
        raise ValueError("Model call failed.") from None
    if not isinstance(raw, str):
        prefix = f"{stage}: " if stage else ""
        raise ValueError(f"{prefix} Invalid model output. Nothing saved. Retry.")
    text = raw.lstrip(" \t\r\n\ufeff").rstrip(" \t\r\n")
    if not text:
        raise _json_failure(stage, "Empty response")
    try:
        candidate = _extract_json_candidate(text)
    except ValueError as error:
        raise _json_failure(stage, str(error)) from None
    candidate = candidate.strip(" \t\r\n")
    if not candidate:
        raise _json_failure(stage, "JSON is empty")
    if not candidate.startswith("{"):
        if candidate.startswith("["):
            reason = "JSON Expected one object, not an array"
        elif candidate.startswith("```"):
            reason = "Extra text or fences. Only one JSON fence allowed"
        else:
            reason = "Expected a single JSON object without commentary"
        raise _json_failure(stage, reason)
    cleaned = _strip_trailing_object_commas(candidate)
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError as error:
        raise _json_failure(stage, _json_syntax_reason(cleaned, error)) from None
    except (ValueError, TypeError):
        raise _json_failure(stage, "JSON Invalid syntax") from None
    if not isinstance(data, dict):
        raise _json_failure(stage, "JSON Expected a single top-level object")
    return data


def _line_index(text, prefix):
    lines = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        lines[f"{prefix}{len(lines) + 1}"] = line
    return lines


def _rebuild_tailored_resume(resume, replacements):
    if not replacements:
        return resume
    raw_lines = resume.splitlines(keepends=True)
    plain_lines = resume.splitlines()
    parts = []
    resume_index = 0
    for raw, content in zip(raw_lines, plain_lines):
        ending = raw[len(content):]
        if not content.strip():
            parts.append(raw)
            continue
        resume_index += 1
        key = f"R{resume_index}"
        if key not in replacements:
            parts.append(raw)
            continue
        leading = len(content) - len(content.lstrip())
        trailing = len(content) - len(content.rstrip())
        prefix = content[:leading]
        suffix = content[len(content) - trailing:] if trailing else ""
        parts.append(prefix + replacements[key] + suffix + ending)
    return "".join(parts)


def _validate_edits(raw_edits, resume, resume_lines=None, *, stage="Generate"):
    if not isinstance(raw_edits, list):
        raise ValueError(f"{stage} Invalid edits.")
    if len(raw_edits) > MAX_EDITS:
        raise ValueError(f"{stage} Too many edits.")
    if resume_lines is None:
        resume_lines = _line_index(resume, "R")
    edits = []
    skipped = []
    seen_ids = set()
    replacements = {}
    for index, edit in enumerate(raw_edits, 1):
        if not isinstance(edit, dict):
            skipped.append((index, "Invalid edit structure"))
            continue
        if "original_id" not in edit:
            skipped.append((index, "Missing source ID"))
            continue
        original_id = edit.get("original_id")
        if not isinstance(original_id, str) or not original_id.strip():
            skipped.append((index, "Invalid source ID"))
            continue
        if original_id not in resume_lines:
            skipped.append((index, "Unknown source ID"))
            continue
        if original_id in seen_ids:
            skipped.append((index, "Duplicate source ID"))
            continue
        seen_ids.add(original_id)
        if "replacement" not in edit:
            skipped.append((index, "Missing replacement"))
            continue
        replacement = edit.get("replacement")
        if not isinstance(replacement, str):
            skipped.append((index, "Invalid replacement field"))
            continue
        issue = _replacement_issue(replacement)
        if issue:
            skipped.append((index, issue))
            continue
        replacement = _NEWLINE_RE.sub(" ", replacement)
        replacements[original_id] = replacement
        edits.append(
            {
                "original_id": original_id,
                "original": resume_lines[original_id],
                "replacement": replacement,
            }
        )

    if skipped and not edits:
        details = _edit_issue_summary(skipped)
        raise ValueError(
            f"{stage} No valid replacements. No edits or results saved: " + details + "."
        )

    tailored = _rebuild_tailored_resume(resume, replacements)
    return edits, tailored, len(skipped), _edit_issue_summary(skipped)


def _validate_cover_letter(value):
    if not isinstance(value, str):
        raise ValueError("Invalid cover letter field.")
    words = value.split()
    if not 1 <= len(words) <= 299:
        raise ValueError("Cover letter word count outside limits.")
    if _CONTROL_RE.search(value):
        raise ValueError("Control characters in cover letter.")
    return value


def _validate_inputs(jd, resume):
    if not isinstance(jd, str) or not jd.strip():
        raise ValueError("Job description required.")
    if not isinstance(resume, str) or not resume.strip():
        raise ValueError("Resume text required.")


def optimize_once(jd, resume, rules, ask, kind):
    if kind not in ("resume", "cover"):
        raise ValueError("kind must be 'resume' or 'cover'")
    _validate_inputs(jd, resume)
    resume_lines = _line_index(resume, "R")
    mode = "resume-optimization" if kind == "resume" else "cover-letter-optimization"
    system = _material_prompt(rules, mode)
    user = json.dumps({"jd": jd, "resume_lines": resume_lines}, ensure_ascii=False)
    result = _ask_json(ask, system, user, stage="Optimize")
    edits, tailored_resume, skipped_edit_count, skipped_edit_reasons = _validate_edits(
        result.get("edits"), resume, resume_lines, stage="Optimize"
    )
    return {
        "edits": edits,
        "tailored_resume": tailored_resume,
        "skipped_edit_count": skipped_edit_count,
        "skipped_edit_reasons": skipped_edit_reasons,
        "material_kind": kind,
    }


def _material_prompt(rules, mode):
    output = {"edits": [{"original_id": "R1", "replacement": "<full revised paragraph>"}]}
    if mode == "resume-and-cover-letter":
        output["cover_letter"] = "<1-299 words>"
    return f"{mode}\n{rules}\n\nReturn JSON only: {json.dumps(output)}"


def _generation_system(rules, kind):
    modes = {"resume": "resume-tailoring", "cover": "cover-letter", None: "resume-and-cover-letter"}
    return _material_prompt(rules, modes[kind])


_JD_EXTRACTION_PROMPT = """Extract distinct, verbatim skills and duties from the JD. Prioritise essential requirements, recurring responsibilities and preferred qualifications. Include meaningful 1–5 word phrases. Keep longer action-object phrases intact when splitting would lose meaning. Preserve contiguous wording, spelling, inflections, punctuation and hyphens.
Use hard for tools, methods, qualifications, domain knowledge and technical duties. Use soft for communication, teamwork, work habits and interpersonal behaviours. Exclude employer names, benefits and slogans.
Return JSON only with two arrays of strings: {"hard": [], "soft": []}. Use an empty array for a category with no matches."""

_USE_JD_PHRASES = (
    "JD extraction is complete. Use jd_phrases.hard and jd_phrases.soft as the wording "
    "guide. Weave relevant phrases verbatim into natural sentences, preserving complete "
    "1–5 word phrases. Keep the prototype's paragraph structure. Its wording is optional."
)


def _validate_calls(calls):
    if type(calls) is not int or calls not in (1, 2):
        raise ValueError("Select one or two calls per document.")


def generation_options(kind, calls):
    """Preserve the original single-call signature for existing provider adapters."""
    _validate_calls(calls)
    options = {"kind": kind} if kind is not None else {}
    if calls == 2:
        options["calls"] = calls
    return options


def _extract_jd_phrases(jd, ask):
    try:
        result = _ask_json(
            ask, _JD_EXTRACTION_PROMPT, json.dumps({"jd": jd}, ensure_ascii=False),
            stage="JD Term extraction",
        )
    except core.ApiError as exc:
        raise core.ApiError(f"JD Term extraction failed. Drafting not started.{exc}") from None
    # Only forward literal spans. Recover original case and ignore whitespace differences.
    source = " ".join(jd.split())
    phrases = {"hard": [], "soft": []}
    seen = set()
    for category in phrases:
        values = result.get(category)
        if not isinstance(values, list):
            raise ValueError(f"JD Term extraction: {category} must be a string array. Drafting not started.")
        for value in values:
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"JD Term extraction: {category} contains invalid phrases. Drafting not started.")
            phrase = " ".join(value.split())
            key = phrase.casefold()
            if key in seen or len(phrase) > len(source):
                continue
            seen.add(key)
            match = re.search(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", source, re.I)
            if match:
                phrases[category].append(match.group())
    if not any(phrases.values()):
        raise ValueError("JD Term extraction: No exact phrases matched. Drafting not started.")
    return phrases


def _run_pipeline(jd, resume, rules, ask, kind=None, *, calls=1):
    _validate_kind(kind)
    _validate_calls(calls)
    resume_lines = _line_index(resume, "R")
    payload = {"jd": jd, "resume_lines": resume_lines}
    if calls == 2:
        payload["jd_phrases"] = _extract_jd_phrases(jd, ask)
        rules = f"{rules}\n\n{_USE_JD_PHRASES}"
    system = _generation_system(rules, kind)
    user = json.dumps(payload, ensure_ascii=False)
    result = _ask_json(ask, system, user, stage="Generate")
    edits, tailored_resume, skipped_edit_count, skipped_edit_reasons = _validate_edits(
        result.get("edits"), resume, resume_lines, stage="Generate"
    )
    out = {
        "edits": edits,
        "tailored_resume": tailored_resume,
        "skipped_edit_count": skipped_edit_count,
        "skipped_edit_reasons": skipped_edit_reasons,
        "items": [],
        "skipped_count": 0,
        "cover_letter": "",
    }
    if kind is None:
        out["cover_letter"] = _validate_cover_letter(result.get("cover_letter"))
    else:
        out["material_kind"] = kind
    return out


def _response_content(response):
    if not isinstance(response, dict):
        raise core.ApiError("DeepSeek Invalid response. Nothing saved.")
    if response.get("error"):
        raise core.ApiError("DeepSeek API error. Check model and service status.")
    choices = response.get("choices")
    if not isinstance(choices, list) or not choices:
        raise core.ApiError("DeepSeek Missing or invalid choices.")
    choice = choices[0]
    if not isinstance(choice, dict):
        raise core.ApiError("DeepSeek Missing or invalid choices.")
    finish_reason = choice.get("finish_reason")
    if not isinstance(finish_reason, str):
        raise core.ApiError("DeepSeek Missing or invalid finish_reason.")
    if finish_reason == "content_filter":
        raise core.ApiError("Content filtered. Nothing saved.")
    if finish_reason == "length":
        raise core.ApiError("Output truncated at length limit. Nothing saved.")
    if finish_reason != "stop":
        raise core.ApiError("Model stopped unexpectedly. Nothing saved.")
    message = choice.get("message")
    if not isinstance(message, dict):
        raise core.ApiError("DeepSeek Missing or invalid message.")
    content = message.get("content")
    if not isinstance(content, str) or not content.strip():
        raise core.ApiError("Model returned empty text. Nothing saved.")
    return content


def _deepseek_ask(key):
    def ask(system, user):
        payload = {
            "model": os.getenv("DEEPSEEK_MODEL", "deepseek-flash"),
            "response_format": {"type": "json_object"},
            "thinking": {"type": "disabled"},
            "max_tokens": 4096,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }
        response = core.api(key, "chat/completions", payload)
        return _response_content(response)
    return ask


def generate(jd, resume, rules_path, ask, kind=None, *, calls=1):
    _validate_inputs(jd, resume)
    _validate_kind(kind)
    if not callable(ask):
        raise ValueError("Model function unavailable.")
    rules = _load_rules(rules_path)
    return _run_pipeline(jd, resume, rules, ask, kind=kind, calls=calls)


def deepseek_generate(key, jd, resume, rules_path, kind=None, *, calls=1):
    _validate_inputs(jd, resume)
    _validate_kind(kind)
    _validate_calls(calls)
    rules = _load_rules(rules_path)
    core.check(key)
    try:
        return _run_pipeline(jd, resume, rules, _deepseek_ask(key), kind=kind, calls=calls)
    except core.ApiError:
        raise
    except ValueError as error:
        raise core.ApiError(str(error)) from None
