"""Safe per-session diagnostic logs for the source-import receiver.

The log API intentionally accepts only validated protocol metadata.  It never
accepts free-form titles, descriptions, tokens, origins or URLs, so callers
cannot accidentally persist sensitive job text or tracking links.
"""
from search_sites import SITES, valid_id
import secrets
import threading
from datetime import datetime
from pathlib import Path


EVENT_CODES = (
    "begin",
    "done",
    "stop",
    "filter",
    "left",
    "login",
    "empty",
    "no_detail",
    "exception",
    "card_missing",
    "card_invalid",
    "url_mismatch",
    "link_missing",
    "title_mismatch",
    "stale_body",
    "more_timeout",
    "detail_timeout",
    "send_failed",
    "send_timeout",
    "session_invalid",
    "desktop_error",
    "missing_body",
)
EVENT_CODE_SET = frozenset(EVENT_CODES)
SCAN_FAILURE_CODES = EVENT_CODES[
    EVENT_CODES.index("card_missing"):EVENT_CODES.index("desktop_error") + 1
]
ABORT_EVENT_CODES = frozenset(
    ("filter", "left", "login", "empty", "no_detail", "exception"))

EVENT_REASONS = {
    "begin": "Page started",
    "done": "Page complete",
    "stop": "Import stopped",
    "filter": "Page or filters changed",
    "left": "Left page",
    "login": "Sign-in required",
    "empty": "No results",
    "no_detail": "Select a job in split view",
    "exception": "Extension error",
    "card_missing": "Missing job card",
    "card_invalid": "Invalid card",
    "url_mismatch": "Wrong job link",
    "link_missing": "Missing job link",
    "title_mismatch": "Title mismatch",
    "stale_body": "Previous description still visible",
    "more_timeout": "Expand timed out",
    "detail_timeout": "Details timed out",
    "send_failed": "Job send failed",
    "send_timeout": "Job send timed out",
    "session_invalid": "Invalid session",
    "desktop_error": "Desktop error",
    "missing_body": "Missing description",
}

ITEM_STATUS_REASONS = {
    "added": "Added",
    "updated": "Updated",
    "existing": "Existing",
    "archived": "Archived",
    "deleted": "Marked deleted",
    "partial": "Incomplete",
}

ITEM_FAILURE_REASONS = {
    "invalid_item": "Job field mismatch",
    "session_invalid": "Invalid or ended session",
    "import_failed": "Job save failed",
    "invalid_result": "Unexpected result",
    "timeout": "Desktop timed out",
    "service_closed": "Service shutting down",
    "desktop_unavailable": "Desktop window closed",
    "source_error": "Source error",
}

# Hard caps keep a long-running or misbehaving extension from filling the disk.
MAX_EVENTS_PER_SESSION = 1000
MAX_ITEMS_PER_SESSION = 20000
MAX_RECORDS_PER_SESSION = 25000

_EVENT_KEYS = frozenset(("page", "index", "id", "code"))



def validate_event(data, source="linkedin"):
    """Validate and return only the four fixed event fields."""
    if not isinstance(data, dict):
        raise ValueError("event must be an object")
    if set(data) != _EVENT_KEYS:
        raise ValueError("unexpected event fields")
    page = data["page"]
    index = data["index"]
    if type(page) is not int or not 1 <= page <= 100000:
        raise ValueError("invalid page")
    if type(index) is not int or not 0 <= index <= 1000:
        raise ValueError("invalid index")
    job_id = data["id"]
    if not isinstance(job_id, str):
        raise ValueError("invalid id")
    if job_id and not valid_id(source, job_id):
        raise ValueError("invalid id")
    code = data["code"]
    if not isinstance(code, str) or code not in EVENT_CODE_SET:
        raise ValueError("invalid code")
    return {"page": page, "index": index, "id": job_id, "code": code}


def _timestamp():
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


def _safe_job_id(value, source):
    if isinstance(value, bool):
        return "-"
    if isinstance(value, int):
        value = str(value)
    if valid_id(source, value):
        return value
    return "-"


def _safe_page(value):
    if type(value) is int and 1 <= value <= 100000:
        return str(value)
    return "-"


class SessionLog:
    """One UTF-8, line-flushed log file owned by one authorized session."""

    def __init__(self, path, _handle=None, source="linkedin"):
        self.source = source
        self.path = Path(path)
        self._handle = (
            _handle if _handle is not None
            else open(self.path, "a", encoding="utf-8", newline="\n")
        )
        self._lock = threading.Lock()
        self._closed = False
        self._ended = False
        self._broken = False
        self._records = 0
        self._items = 0
        self._item_success = 0
        self._item_failure = 0
        self._items_dropped = 0
        self._events = 0
        self._events_dropped = 0
        self._records_dropped = 0
        self._status_counts = {key: 0 for key in ITEM_STATUS_REASONS}
        self._event_counts = {key: 0 for key in EVENT_CODES}
        self._open_pages = set()
        self._aborted = False
        self._stopped = False
        with self._lock:
            self._write_unlocked("Session start | Source=" + SITES[source][0])

    def _write_unlocked(self, message):
        if self._closed or self._broken:
            return False
        if self._records >= MAX_RECORDS_PER_SESSION:
            self._records_dropped += 1
            return False
        line = f"[{_timestamp()}] {message}\n"
        try:
            self._handle.write(line)
            self._handle.flush()
        except Exception:
            self._broken = True
            return False
        self._records += 1
        return True

    def log_item(self, *, page=1, job_id="", status=None, failure=None):
        """Write one validated item outcome; never write arbitrary fields."""
        with self._lock:
            if self._closed or self._broken:
                return False
            if self._items >= MAX_ITEMS_PER_SESSION:
                self._items_dropped += 1
                return False
            safe_id = _safe_job_id(job_id, self.source)
            safe_page = _safe_page(page)
            if status is not None:
                if status not in ITEM_STATUS_REASONS:
                    return False
                message = (
                    f"Job record | pages={safe_page} | JobID={safe_id} | "
                    f"Status={status} | Result={ITEM_STATUS_REASONS[status]}"
                )
            else:
                if failure not in ITEM_FAILURE_REASONS:
                    return False
                message = (
                    f"Job record | pages={safe_page} | JobID={safe_id} | "
                    f"Status=Failed | Code={failure} | "
                    f"Reason={ITEM_FAILURE_REASONS[failure]}"
                )
            if not self._write_unlocked(message):
                return False
            self._items += 1
            if status is not None:
                self._item_success += 1
                self._status_counts[status] += 1
            else:
                self._item_failure += 1
            return True

    def log_event(self, event):
        """Append one strictly validated diagnostic event within the cap."""
        try:
            safe = validate_event(event, self.source)
        except (TypeError, ValueError):
            return False
        with self._lock:
            if self._closed or self._broken:
                return False
            if self._events >= MAX_EVENTS_PER_SESSION:
                self._events_dropped += 1
                return False
            message = (
                f"Diagnostic event | pages={safe['page']} | Sequence={safe['index']} | "
                f"JobID={_safe_job_id(safe['id'], self.source)} | Status={safe['code']} | "
                f"Details={EVENT_REASONS[safe['code']]}"
            )
            if not self._write_unlocked(message):
                return False
            self._events += 1
            self._event_counts[safe["code"]] += 1
            if safe["code"] == "begin":
                self._open_pages.add(safe["page"])
            elif safe["code"] == "done":
                self._open_pages.discard(safe["page"])
            elif safe["code"] == "stop":
                self._stopped = True
                self._open_pages.discard(safe["page"])
            elif safe["code"] in ABORT_EVENT_CODES:
                self._aborted = True
                self._open_pages.discard(safe["page"])
            return True

    def log_end(self):
        """Write the final statistics line once, then close the file."""
        with self._lock:
            if self._ended:
                return False
            self._ended = True
            status_text = ", ".join(
                f"{ITEM_STATUS_REASONS[key]}={self._status_counts[key]}"
                for key in ITEM_STATUS_REASONS
            )
            scan_failures = sum(
                self._event_counts[key] for key in SCAN_FAILURE_CODES
            )
            if self._aborted:
                end_text = "Abnormal end (aborted)"
            elif self._stopped:
                end_text = "Normal end (user stopped)"
            elif self._open_pages:
                end_text = "Abnormal end (no completion or stop event)"
            else:
                end_text = "Normal end"
            event_text = ", ".join(
                f"{key}={self._event_counts[key]}" for key in EVENT_CODES
            )
            desktop_message = (
                f"Session end | Desktop totals: records ={self._items} "
                f"Succeeded={self._item_success} Failed={self._item_failure} "
                f"Omitted jobs={self._items_dropped} Events={self._events} "
                f"Omitted events={self._events_dropped} "
                f"Omitted records={self._records_dropped} | Result: {status_text}"
            )
            browser_message = (
                f"Browser diagnostics | Scan failed={scan_failures} "
                f"Missing text={self._event_counts['missing_body']} "
                f"End status={end_text} | Event counts: {event_text}"
            )
            written = self._write_unlocked(desktop_message)
            written = self._write_unlocked(browser_message) and written
            self._closed = True
            try:
                self._handle.close()
            except Exception:
                pass
            return written

    def close(self):
        return self.log_end()


def _open_session_log(directory, source="linkedin"):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    for _ in range(20):
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        suffix = secrets.token_hex(4)
        path = directory / f"{stamp}-{suffix}.log"
        try:
            handle = open(path, "x", encoding="utf-8", newline="\n")
        except FileExistsError:
            continue
        return SessionLog(path, _handle=handle, source=source)
    raise OSError("could not allocate session log filename")


def create_session_log(directory):
    """Create one uniquely named session log; caller handles failures."""
    return _open_session_log(directory)


class SearchLogManager:
    """Lazy directory owner: no file or directory is touched until a session."""

    def __init__(self, directory):
        self.directory = Path(directory)

    def open_session(self, source="linkedin"):
        try:
            return _open_session_log(self.directory, source)
        except Exception:
            return None


SearchLog = SessionLog
open_session_log = create_session_log
