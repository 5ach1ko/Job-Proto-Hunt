"""Stable material folder names, per-job preference memory and lookup."""
import json
import logging
import os
import re
import stat
from collections.abc import Mapping
from pathlib import Path

try:
    import preferences
except Exception:
    # Retried lazily so minimal contexts/tests can still import this module.
    preferences = None

OUTPUT_PREF = "application_output_dir"
FOLDERS_PREF = "application_material_folders"
MATERIAL_NONE = "Not generated"
MATERIAL_RESUME_ONLY = "Resume only"
MATERIAL_COVER_ONLY = "Cover only"
MATERIAL_BOTH = "Both"
MATERIAL_STATUSES = (MATERIAL_NONE, MATERIAL_RESUME_ONLY, MATERIAL_COVER_ONLY, MATERIAL_BOTH)
_INITIAL_DEFAULT_OUTPUT_DIR = Path.home() / "Documents" / "Application documents"
DEFAULT_OUTPUT_DIR = _INITIAL_DEFAULT_OUTPUT_DIR

_MAX_FOLDER_LENGTH = 121
_WIN_INVALID = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
_RESUME_FILE = re.compile(r"^username_resume(?:\s*\(\d+\))?\.docx$", re.IGNORECASE)
_COVER_FILE = re.compile(r"^username_coverletter(?:\s*\(\d+\))?\.docx$", re.IGNORECASE)
_RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL"}
_RESERVED_NAMES.update(f"COM{i}" for i in range(1, 10))
_RESERVED_NAMES.update(f"LPT{i}" for i in range(1, 10))
_SOURCE_PRIORITY = (
    ("linkedin", "LinkedIn"),
    ("seek", "SEEK"),
    ("indeed", "Indeed"),
)
_MANUAL_SOURCES = {"manual", "local"}
_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
logger = logging.getLogger(__name__)


def _safe_component(value, fallback, limit=60):
    if value is None:
        text = ""
    elif isinstance(value, str):
        text = value
    else:
        text = str(value)
    text = "".join(" " if ch.isspace() else ch for ch in text)
    text = " ".join(text.split())
    text = _WIN_INVALID.sub("_", text)
    text = text.strip(" .")
    if not text:
        text = fallback
    if text.split(".", 1)[0].strip().upper() in _RESERVED_NAMES:
        text = "_" + text
    if len(text) > limit:
        text = text[:limit].rstrip(" .")
    if not text:
        text = fallback
    if text.split(".", 1)[0].strip().upper() in _RESERVED_NAMES:
        text = ("_" + text)[:limit].rstrip(" .") or fallback
    return text


def _legacy_folder_name(job):
    company = _safe_component(job.get("company"), "Unknown company", 60)
    title = _safe_component(job.get("title"), "Untitled job", 60)
    name = f"{company}_{title}"[:121].rstrip(" .")
    if not name:
        name = "Unknown company_Untitled job"
    if name.split(".", 1)[0].strip().upper() in _RESERVED_NAMES:
        name = "_" + name
    return name


def _clean_id(value, limit):
    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, str):
        raw = value.strip()
    elif isinstance(value, int):
        raw = str(value)
    else:
        return ""
    if not raw:
        return ""
    cleaned = _safe_component(raw, "", max(1, limit))
    if not cleaned or cleaned in (".", ".."):
        return ""
    return cleaned


def _stable_name(prefix, raw_id):
    limit = _MAX_FOLDER_LENGTH - len(prefix) - 1
    ident = _clean_id(raw_id, limit)
    if not ident:
        return ""
    name = f"{prefix}_{ident}"
    if len(name) > _MAX_FOLDER_LENGTH:
        name = name[:_MAX_FOLDER_LENGTH].rstrip(" .")
    if not name or name in (".", ".."):
        return ""
    return name


def _source_entries(job):
    entries = []
    raw_sources = job.get("sources")
    if isinstance(raw_sources, (list, tuple)):
        entries.extend(item for item in raw_sources if isinstance(item, Mapping))
    if "source" in job or "source_id" in job:
        entries.append({"source": job.get("source"), "source_id": job.get("source_id")})
    return entries


def _source_key(value):
    return value.strip().lower() if isinstance(value, str) else ""


def folder_name(job):
    """Return a stable, single-component folder name for a job."""
    if not isinstance(job, Mapping):
        job = {}
    entries = _source_entries(job)
    for source_key, prefix in _SOURCE_PRIORITY:
        for entry in entries:
            if _source_key(entry.get("source")) != source_key:
                continue
            name = _stable_name(prefix, entry.get("source_id"))
            if name:
                return name
    name = _stable_name("Local", job.get("job_id"))
    if name:
        return name
    for entry in entries:
        if _source_key(entry.get("source")) in _MANUAL_SOURCES:
            name = _stable_name("Local", entry.get("source_id"))
            if name:
                return name
    return _legacy_folder_name(job)


def _preferences():
    global preferences
    if preferences is not None:
        return preferences
    try:
        import preferences as configured_preferences
    except Exception:
        return None
    preferences = configured_preferences
    return preferences


def _pref_get(name, default=""):
    prefs = _preferences()
    if prefs is None:
        return default
    try:
        value = prefs.get(name, default)
    except Exception:
        return default
    return value if isinstance(value, str) else default


def _pref_set(name, value):
    prefs = _preferences()
    if prefs is None:
        return False
    try:
        result = prefs.set_value(name, value)
    except Exception:
        return False
    return result is not False


def _read_folder_map():
    try:
        parsed = json.loads(_pref_get(FOLDERS_PREF, ""))
    except (TypeError, ValueError):
        return {}
    if not isinstance(parsed, dict):
        return {}
    return {
        key: value
        for key, value in parsed.items()
        if isinstance(key, str) and key and isinstance(value, str) and value
    }


def _absolute_path(path):
    path = Path(path).expanduser()
    if not path.is_absolute():
        path = Path.cwd() / path
    return Path(os.path.abspath(os.fspath(path)))


def remember_folder(job, folder):
    """Best-effort save of the last successful export folder for a job."""
    try:
        if not isinstance(job, Mapping):
            return False
        if not isinstance(folder, (str, os.PathLike)):
            return False
        if isinstance(folder, str) and not folder.strip():
            return False
        stored = _absolute_path(folder)
        name = folder_name(job)
        if not name:
            return False
        mapping = _read_folder_map()
        mapping[name] = str(stored)
        payload = json.dumps(mapping, ensure_ascii=False, sort_keys=True)
        return _pref_set(FOLDERS_PREF, payload)
    except Exception:
        return False


def _is_link_stat(info):
    if stat.S_ISLNK(info.st_mode):
        return True
    attrs = getattr(info, "st_file_attributes", 0)
    return bool(attrs & _REPARSE_POINT)


def _is_regular_file(entry):
    info = entry.stat(follow_symlinks=False)
    return not _is_link_stat(info) and stat.S_ISREG(info.st_mode)


def material_status(folder):
    """Return the material status based on actual files in the folder."""
    if not folder:
        return MATERIAL_NONE
    try:
        entries = os.scandir(folder)
    except (FileNotFoundError, NotADirectoryError):
        return MATERIAL_NONE
    except OSError:
        logger.warning("Material folder is not accessible")
        return MATERIAL_NONE
    has_resume = False
    has_cover = False
    try:
        with entries:
            for entry in entries:
                is_resume = _RESUME_FILE.fullmatch(entry.name) is not None
                is_cover = _COVER_FILE.fullmatch(entry.name) is not None
                if not (is_resume or is_cover):
                    continue
                if (is_resume and has_resume) or (is_cover and has_cover):
                    continue
                try:
                    if not _is_regular_file(entry):
                        continue
                except FileNotFoundError:
                    continue
                except OSError:
                    logger.warning("Material file is not accessible")
                    continue
                if is_resume:
                    has_resume = True
                else:
                    has_cover = True
                if has_resume and has_cover:
                    break
    except OSError:
        logger.warning("Material folder could not be read completely")
    if has_resume and has_cover:
        return MATERIAL_BOTH
    if has_resume:
        return MATERIAL_RESUME_ONLY
    if has_cover:
        return MATERIAL_COVER_ONLY
    return MATERIAL_NONE


def _is_safe_directory(path):
    try:
        info = os.lstat(path)
    except OSError:
        return False
    if _is_link_stat(info) or not stat.S_ISDIR(info.st_mode):
        return False
    return True


def _default_output_dir():
    try:
        if DEFAULT_OUTPUT_DIR != _INITIAL_DEFAULT_OUTPUT_DIR:
            return Path(DEFAULT_OUTPUT_DIR).expanduser()
        return Path.home() / "Documents" / "Application documents"
    except (OSError, RuntimeError, ValueError, TypeError):
        return Path.cwd() / "Documents" / "Application documents"


def find_folder(job):
    """Return the remembered or currently derivable material folder, if it exists."""
    try:
        if not isinstance(job, Mapping):
            return None
        name = folder_name(job)
        if not name:
            return None
        # Linking another board can change the preferred prefix. Keep older exports accessible.
        names = [name]
        for entry in _source_entries(job):
            if _source_key(entry.get("source")) in dict(_SOURCE_PRIORITY):
                alternate = folder_name(entry)
                if alternate and alternate not in names:
                    names.append(alternate)
        remembered = _read_folder_map()
        output_text = _pref_get(OUTPUT_PREF, "").strip()
        base = None
        if output_text:
            try:
                base = Path(output_text).expanduser()
            except (OSError, RuntimeError, ValueError, TypeError):
                base = None
        if base is None:
            base = _default_output_dir()
        for key in names:
            if remembered.get(key):
                try:
                    candidate = Path(remembered[key]).expanduser()
                except (OSError, RuntimeError, ValueError, TypeError):
                    candidate = None
                if candidate is not None and _is_safe_directory(candidate):
                    return candidate
            candidate = base / key
            if _is_safe_directory(candidate):
                return candidate
        return None
    except (OSError, RuntimeError, ValueError, TypeError):
        logger.warning("Unable to resolve job material folder")
        return None
