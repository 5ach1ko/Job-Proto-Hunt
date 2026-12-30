"""Natural text sorting plus UTC date/number sorting shared by both tables."""
from datetime import datetime, timezone
import functools
import math
import os


try:
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        _strcmp_logical = ctypes.windll.shlwapi.StrCmpLogicalW
        _strcmp_logical.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR)
        _strcmp_logical.restype = ctypes.c_int
    else:
        _strcmp_logical = None
except (AttributeError, ImportError, OSError):
    _strcmp_logical = None


class SortState:
    """Remember the sortable column and direction; new columns reset direction."""

    def __init__(self, defaults):
        self.defaults = dict(defaults)
        self.column = None
        self.descending = False

    def click(self, column):
        if column not in self.defaults:
            return False
        if self.column == column:
            self.descending = not self.descending
        else:
            self.column = column
            self.descending = bool(self.defaults[column])
        return True

    def arrow(self, column):
        if self.column != column:
            return ""
        return " ▼" if self.descending else " ▲"


def is_empty(value):
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    return False


def _fallback_compare(left, right):
    i = j = 0
    left_length, right_length = len(left), len(right)
    while i < left_length and j < right_length:
        a, b = left[i], right[j]
        if "0" <= a <= "9" and "0" <= b <= "9":
            i2, j2 = i, j
            while i2 < left_length and "0" <= left[i2] <= "9":
                i2 += 1
            while j2 < right_length and "0" <= right[j2] <= "9":
                j2 += 1
            an, bn = int(left[i:i2]), int(right[j:j2])
            if an != bn:
                return -1 if an < bn else 1
            i, j = i2, j2
            continue
        if a != b:
            return -1 if a < b else 1
        i += 1
        j += 1
    if left_length == right_length:
        return 0
    return -1 if left_length < right_length else 1


def natural_compare(left, right):
    """Case-insensitive natural comparison, using StrCmpLogicalW on Windows."""
    a = "" if left is None else str(left)
    b = "" if right is None else str(right)
    a, b = a.casefold(), b.casefold()
    if _strcmp_logical is not None:
        try:
            result = _strcmp_logical(a, b)
            return -1 if result < 0 else (1 if result > 0 else 0)
        except Exception:
            pass
    return _fallback_compare(a, b)


def parse_utc(value):
    """Parse a UTC ISO value (or SQLite timestamp) into an aware UTC datetime."""
    if is_empty(value):
        return None
    if isinstance(value, datetime):
        parsed = value
    else:
        text = str(value).strip()
        if text.endswith(("Z", "z")):
            text = text[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(text)
        except (TypeError, ValueError):
            return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    try:
        return parsed.astimezone(timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def local_date(value):
    """Display a UTC ISO timestamp as the local calendar date YYYY-MM-DD."""
    parsed = parse_utc(value)
    if parsed is None:
        return ""
    try:
        local = parsed.astimezone()
    except (OverflowError, OSError, ValueError):
        local = parsed
    return f"{local.year:04d}-{local.month:02d}-{local.day:02d}"


def job_date(job):
    """Return the job's updated time, falling back to its creation time."""
    return job.get("latest_import") or job.get("updated_at") or job.get("created_at")


def _to_number(value):
    if is_empty(value):
        return None
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            return None
        return value
    text = str(value).strip()
    if text.endswith("%"):
        text = text[:-1]
    if "%" in text:
        return None
    text = text.strip()
    if not text:
        return None
    try:
        number = float(text)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _sorted(items, getter, is_blank, compare, descending):
    def compare_items(left, right):
        lv, rv = getter(left), getter(right)
        le, re = is_blank(lv), is_blank(rv)
        if le or re:
            if le and re:
                return 0
            return 1 if le else -1
        result = compare(lv, rv)
        if result == 0:
            return 0
        return -result if descending else result

    return sorted(items, key=functools.cmp_to_key(compare_items))


def sort_text(items, getter, descending=False):
    """Natural text sort; empty values always come last."""
    return _sorted(items, getter, is_empty, natural_compare, descending)


def sort_number(items, getter, descending=False):
    """Numeric sort; None/blank/non-numeric values always come last."""
    return _sorted(
        items,
        lambda item: _to_number(getter(item)),
        lambda value: value is None,
        lambda left, right: -1 if left < right else (1 if left > right else 0),
        descending,
    )


def sort_datetime(items, getter, descending=False):
    """UTC timestamp sort; blank/invalid timestamps always come last."""
    return _sorted(
        items,
        lambda item: parse_utc(getter(item)),
        lambda value: value is None,
        lambda left, right: -1 if left < right else (1 if left > right else 0),
        descending,
    )
