"""Small local preference store and the app's DPAPI-protected API key cache.

Only non-secret values belong in settings.json. The DeepSeek API key is stored
in a separate file encrypted for the current Windows user via Gmail's existing
DPAPI helper. Missing, corrupt or unwritable settings never stop the app.
"""
import json
import os
from pathlib import Path
import re
import tempfile
import threading

import gmail_sync


APP_DIR_NAME = "Job Proto Hunt - username"
FALLBACK_DIR_NAME = ".job_proto_hunt_username"
SETTINGS_FILE_NAME = "settings.json"
API_KEY_FILENAME = "api_key.dpapi"

_LOCK = threading.RLock()
_SECRET_NAME_RE = re.compile(
    r"(?i)(api[_-]?key|apikey|secret|password|passwd|credential|authorization)"
)


def _as_text(value):
    if isinstance(value, str):
        return value
    if value is None:
        return ""
    try:
        return str(value)
    except Exception:
        return ""


def settings_dir():
    """Return the per-user settings directory, following LOCALAPPDATA at call time."""
    raw = os.environ.get("LOCALAPPDATA", "")
    try:
        if isinstance(raw, str) and raw.strip():
            return Path(raw.strip()).expanduser() / APP_DIR_NAME
        return Path.home() / FALLBACK_DIR_NAME
    except Exception:
        try:
            return Path.home() / FALLBACK_DIR_NAME
        except Exception:
            return Path.cwd() / FALLBACK_DIR_NAME


def settings_path():
    return settings_dir() / SETTINGS_FILE_NAME


def api_key_path():
    return settings_dir() / API_KEY_FILENAME


def _read_settings():
    try:
        path = settings_path()
        if not path.is_file():
            return {}
        text = path.read_text(encoding="utf-8")
        data = json.loads(text)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, TypeError, UnicodeError):
        return {}


def _looks_secret(name):
    normalized = _as_text(name).strip().lower().replace("-", "_").replace(".", "_")
    if not normalized:
        return False
    if normalized == "key":
        return True
    if _SECRET_NAME_RE.search(normalized):
        return True
    if normalized.endswith(("_key", "_token", "_credential", "_credentials")):
        return True
    return False


def _atomic_write_bytes(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = None
    tmp_path = None
    try:
        fd, tmp_name = tempfile.mkstemp(
            prefix=path.name + ".", suffix=".tmp", dir=str(path.parent)
        )
        tmp_path = Path(tmp_name)
        with os.fdopen(fd, "wb") as handle:
            fd = None
            handle.write(payload)
            handle.flush()
            try:
                os.fsync(handle.fileno())
            except OSError:
                pass
        os.replace(str(tmp_path), str(path))
        tmp_path = None
        return True
    except Exception:
        return False
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if tmp_path is not None:
            try:
                tmp_path.unlink()
            except OSError:
                pass


def get(name, default=""):
    """Return a stored string (or default) without raising on corrupt settings."""
    fallback = _as_text(default)
    try:
        key = _as_text(name)
        if not key or _looks_secret(key):
            return fallback
        data = _read_settings()
        if key not in data:
            return fallback
        value = data.get(key)
        if isinstance(value, str):
            return value
        return _as_text(value)
    except Exception:
        return fallback


def set_value(name, value):
    """Atomically store a non-secret string. Secret-like names are refused."""
    try:
        key = _as_text(name)
        if not key or not key.strip() or _looks_secret(key):
            return False
        text = _as_text(value)
        with _LOCK:
            data = _read_settings()
            data[key] = text
            payload = json.dumps(
                data, ensure_ascii=False, indent=2, sort_keys=True
            ).encode("utf-8")
            return _atomic_write_bytes(settings_path(), payload)
    except Exception:
        return False


def initial_dir(name):
    """Return the remembered directory itself, a remembered file's parent, or ''."""
    try:
        value = get(name, "").strip()
        if not value:
            return ""
        path = Path(value).expanduser()
        if path.is_dir():
            return str(path)
        if path.is_file():
            return str(path.parent)
        return ""
    except (OSError, RuntimeError, ValueError, TypeError):
        return ""


def save_api_key(value):
    """Encrypt and atomically store the app key for the current Windows user."""
    try:
        if isinstance(value, (bytes, bytearray)):
            text = bytes(value).decode("utf-8").strip()
        else:
            text = _as_text(value).strip()
        if not text:
            return False
        raw = text.encode("utf-8")
        encrypted = gmail_sync.protect(raw, decrypt=False)
        if not isinstance(encrypted, (bytes, bytearray)) or not encrypted:
            return False
        with _LOCK:
            return _atomic_write_bytes(api_key_path(), bytes(encrypted))
    except Exception:
        return False


def load_api_key():
    """Read and decrypt the app key. Any failure returns '' with no plaintext fallback."""
    try:
        path = api_key_path()
        if not path.is_file():
            return ""
        encrypted = path.read_bytes()
        if not encrypted:
            return ""
        raw = gmail_sync.protect(encrypted, decrypt=True)
        if not isinstance(raw, (bytes, bytearray)):
            return ""
        return bytes(raw).decode("utf-8").strip()
    except Exception:
        return ""


def clear_api_key():
    """Delete only this app's cached key file; never touch Gmail/DSH credentials."""
    try:
        path = api_key_path()
        if path.exists():
            path.unlink()
        return True
    except OSError:
        return False
