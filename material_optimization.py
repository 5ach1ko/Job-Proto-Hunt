"""Optimize existing job-specific drafts into new tailored DOCX files."""

import hashlib
import os
import re
import stat
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import application_export
import application_ui
import job_fit
import material_paths
import resume_draft

KINDS = ("resume", "cover")
MODELS = ("DeepSeek", "Codex")
KIND_LABELS = {"resume": "Resume", "cover": "Cover letter"}
TAILORED_NAMES = {
    "resume": "username_resume_tailored.docx",
    "cover": "username_coverletter_tailored.docx",
}
_EXACT_NAMES = {"resume": "username_resume.docx", "cover": "username_coverletter.docx"}
_NUMBERED = {
    "resume": re.compile(r"^username_resume\s*\((\d+)\)\.docx$", re.IGNORECASE),
    "cover": re.compile(r"^username_coverletter\s*\((\d+)\)\.docx$", re.IGNORECASE),
}
_CHANGED = "Original changed or unavailable. Scan again."
_CHANGED_DURING = "Original changed during optimization. No file written. Scan again."


@dataclass(frozen=True)
class Task:
    job: dict
    kind: str
    source: Path
    text: str
    rules: str
    jd: str
    fingerprint: str


def _is_link_stat(info):
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0)
        & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    )


def _entry_is_regular(entry):
    try:
        info = entry.stat(follow_symlinks=False)
    except FileNotFoundError:
        return False
    return stat.S_ISREG(info.st_mode) and not _is_link_stat(info)


_TAILORED = {
    kind: re.compile(rf"{re.escape(Path(name).stem)}(?:\s*\([1-9][0-9]*\))?\.docx", re.IGNORECASE)
    for kind, name in TAILORED_NAMES.items()
}


def scan_materials(job):
    folder = material_paths.find_folder(job)
    if folder is None:
        return {}, set()
    folder, exact, best = Path(folder), {}, {}
    optimized = set()
    with os.scandir(folder) as it:
        for entry in it:
            lower = entry.name.lower()
            for kind in KINDS:
                if _TAILORED[kind].fullmatch(entry.name):
                    if _entry_is_regular(entry):
                        optimized.add(kind)
                    continue
                if lower == _EXACT_NAMES[kind]:
                    if _entry_is_regular(entry):
                        exact[kind] = folder / entry.name
                    continue
                match = _NUMBERED[kind].fullmatch(entry.name)
                if match is None or not _entry_is_regular(entry):
                    continue
                candidate = (int(match.group(1)), lower)
                if kind not in best or candidate > best[kind][0]:
                    best[kind] = (candidate, folder / entry.name)
    result = {}
    for kind in KINDS:
        if kind in exact:
            result[kind] = exact[kind]
        elif kind in best:
            result[kind] = best[kind][1]
    return result, optimized


def scan(job):
    return scan_materials(job)[0]


def _fingerprint(path):
    path = Path(path)
    try:
        info = os.lstat(path)
    except OSError:
        raise ValueError("Cannot read original.") from None
    if _is_link_stat(info) or not stat.S_ISREG(info.st_mode):
        raise ValueError("Original must be a safe regular file.")
    digest = hashlib.sha256()
    try:
        with open(path, "rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
    except OSError:
        raise ValueError("Cannot read original.") from None
    return digest.hexdigest()


def _verify_source(source, expected, message):
    try:
        current = _fingerprint(source)
    except ValueError:
        raise ValueError(message) from None
    if current != expected:
        raise ValueError(message)


def _job_issue(job):
    if not isinstance(job, Mapping):
        return "Invalid job data"
    if job.get("deleted"):
        return "Job deleted"
    if job.get("jd_label") != "Confirmed":
        return "Unconfirmed description"
    body, raw_id = job.get("jd"), job.get("job_id")
    if not isinstance(body, str):
        return "Invalid job description"
    if not body.strip():
        return "Empty description"
    if not isinstance(raw_id, str) or not raw_id.strip():
        return "Invalid job ID"
    return ""


def _dedupe_key(job):
    raw_id = job.get("job_id") if isinstance(job, Mapping) else None
    if isinstance(raw_id, str) and raw_id.strip():
        return ("id", raw_id.strip())
    return ("obj", id(job))


def _skip_text(job, kind, reason):
    title = str(job.get("title") or "").strip() if isinstance(job, Mapping) else ""
    return f"{title or 'Untitled job'} · {KIND_LABELS[kind]}({kind}): {reason}, Skipped "


def _check_rules(rules, empty_message):
    if not isinstance(rules, str) or not rules.strip():
        raise ValueError(empty_message)
    if len(rules) > resume_draft.MAX_RULES_CHARS:
        raise ValueError("Rules empty or too long.")


def _load_kind_rules(kind, rules_paths):
    label = KIND_LABELS[kind]
    raw = rules_paths.get(kind) if isinstance(rules_paths, Mapping) else None
    try:
        if raw is None:
            raise ValueError("No rules file selected")
        if isinstance(raw, str) and not raw.strip():
            raise ValueError("Missing rules path")
        if not isinstance(raw, (str, os.PathLike)):
            raise ValueError("Invalid rules path")
        rules = resume_draft._load_rules(Path(raw))
        _check_rules(rules, "Empty or invalid rules file.")
    except (ValueError, TypeError, OSError) as exc:
        detail = str(exc).strip() or type(exc).__name__
        return None, f"{label} Optimization rules unavailable: {detail}"
    return rules, ""


def prepare(jobs, kinds, rules_paths):
    """Validate jobs and build immutable tasks plus English skip notices."""
    selected = [kind for kind in KINDS if kinds and kind in kinds]
    rule_values, rule_errors = {}, {}
    for kind in selected:
        rules, error = _load_kind_rules(kind, rules_paths)
        if error:
            rule_errors[kind] = error
        else:
            rule_values[kind] = rules
    tasks, skips, seen = [], [], set()
    for job in jobs:
        job_key = _dedupe_key(job)
        pending = [kind for kind in selected if (job_key, kind) not in seen]
        seen.update((job_key, kind) for kind in pending)
        if not pending:
            continue
        valid = []
        for kind in pending:
            if kind in rule_errors:
                skips.append(_skip_text(job, kind, rule_errors[kind]))
            else:
                valid.append(kind)
        if not valid:
            continue
        issue = _job_issue(job)
        if issue:
            skips.extend(_skip_text(job, kind, issue) for kind in valid)
            continue
        try:
            originals = scan(job)
        except OSError as exc:
            reason = "Cannot read application folder: " + (str(exc).strip() or "I/O Error")
            skips.extend(_skip_text(job, kind, reason) for kind in valid)
            continue
        jd = application_ui._application_jd(job)
        for kind in valid:
            label, source = KIND_LABELS[kind], originals.get(kind)
            if source is None:
                skips.append(_skip_text(job, kind, f"Original {label} file missing"))
                continue
            source = Path(source)
            try:
                fingerprint = _fingerprint(source)
                text = job_fit.resume_text(source)
                _verify_source(source, fingerprint, "Original file changed.")
            except (ValueError, OSError) as exc:
                detail = str(exc).strip() or "Cannot read "
                skips.append(_skip_text(job, kind, f"Original {label} file invalid: {detail}"))
                continue
            if not isinstance(text, str) or not text.strip():
                skips.append(_skip_text(job, kind, f"Original {label} is empty"))
                continue
            tasks.append(Task(dict(job), kind, source, text, rule_values[kind], jd, fingerprint))
    return tasks, skips


def _normalize_text(text):
    lines = (
        " ".join(line.split())
        for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    )
    return "\n".join(line for line in lines if line).strip()


def _optimize_with_model(model, key, jd, text, rules, kind):
    """One model call per material file for either DeepSeek or Codex."""
    if model == "DeepSeek":
        import core
        core.check(key)
        ask = resume_draft._deepseek_ask(key)
        return resume_draft.optimize_once(jd, text, rules, ask, kind)

    if model == "Codex":
        import codex_provider
        codex_path = codex_provider._find_codex()
        env = codex_provider._safe_env()
        with tempfile.TemporaryDirectory(prefix="codex-provider-") as directory:
            workdir = Path(directory)
            codex_provider._require_chatgpt_login(codex_path, workdir, env)
            ask = codex_provider._make_ask(codex_path, workdir, env)
            return resume_draft.optimize_once(jd, text, rules, ask, kind)

    raise ValueError(f"unsupported model: {model}")


def optimize(task, model, key):
    """Generate a reviewed draft and save it as a new tailored DOCX beside its source."""
    kind = task.kind
    if kind not in KINDS:
        raise ValueError("Expected resume or cover.")
    if model not in MODELS:
        raise ValueError("Select DeepSeek or Codex only.")
    try:
        source = Path(task.source)
    except (TypeError, ValueError):
        raise ValueError("Invalid original path.") from None
    text, rules, jd = task.text, task.rules, task.jd
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Empty source text.")
    _check_rules(rules, "Missing or invalid rules.")
    if not isinstance(jd, str) or not jd.strip():
        raise ValueError("Missing or invalid job description.")
    expected = task.fingerprint
    _verify_source(source, expected, _CHANGED)
    draft = _optimize_with_model(model, key, jd, text, rules, kind)
    if not isinstance(draft, dict):
        raise ValueError("Invalid model response. No file written.")
    edits = draft.get("edits")
    if not isinstance(edits, list) or not edits:
        raise ValueError("No valid edits. No file written.")
    for edit in edits:
        if (
            not isinstance(edit, dict)
            or not isinstance(edit.get("replacement"), str)
            or not edit["replacement"].strip()
        ):
            raise ValueError("Empty edit. No file written.")
    tailored = draft.get("tailored_resume")
    if not isinstance(tailored, str) or not tailored.strip():
        raise ValueError("Empty output. No file written.")
    if _normalize_text(tailored) == _normalize_text(text):
        raise ValueError("No changes. No file written.")
    _verify_source(source, expected, _CHANGED_DURING)
    data = application_export._prepare_resume(source, draft)
    if not isinstance(data, (bytes, bytearray)) or not data:
        raise ValueError("Cannot create a valid output file.")
    _verify_source(source, expected, _CHANGED_DURING)
    written = []
    application_export._create_material_group(
        source.parent.parent,
        source.parent.name,
        ((TAILORED_NAMES[kind], bytes(data)),),
        written_files=written,
    )
    return Path(written[0])
