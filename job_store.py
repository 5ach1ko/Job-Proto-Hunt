"""SQLite Offline job storage and deduplication.

Design:
- jobs and sources are separate. Source key: (source, source_id) .
- Reimporting a platform ID updates its existing job.
- Merge across platforms only for the same employer + with matching requisition ID, or same employer + with identical job-specific application URLs.
- Never merge on generic links or similar titles alone. Flag conflicting records for review.
- Store missing descriptions as pending. Do not replace text with empty data.
- Use bound SQL parameters and one transaction per upsert.
"""

from __future__ import annotations

import re
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

# 只剔除已知跟踪参数，其余查询参数保留，避免误删职位 ID。
TRACKING_PARAMS = {
    "trk", "trackingid", "tracking_id", "ref", "refid", "ref_id", "referrer",
    "referer", "source", "src", "campaign", "campaignid", "utm_source",
    "utm_medium", "utm_campaign", "utm_term", "utm_content", "utm_id", "utm_name",
    "gclid", "fbclid", "msclkid", "yclid", "mc_cid", "mc_eid", "igshid",
    "originalsubdomain", "originalsubdomainfromjobposting", "savedsearcherencoded",
    "position", "pagenum", "advn", "vjk", "xkcb", "from", "fromjk", "vjs", "tk",
    "savedsearchid", "searchid",
}

_GENERIC_SEGMENTS = {
    "", "jobs", "job", "careers", "career", "search", "job-search", "jobsearch",
    "vacancies", "vacancy", "opportunities", "opportunity", "employment",
    "openings", "positions", "work-with-us", "join-us", "index.html",
}

_QUERY_ID_KEYS = {
    "jk", "jobid", "job_id", "jobkey", "currentjobid", "jobrequisitionid",
    "gh_jid", "job", "id",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    job_id TEXT PRIMARY KEY,
    company TEXT NOT NULL DEFAULT '',
    company_key TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    title_key TEXT NOT NULL DEFAULT '',
    location TEXT NOT NULL DEFAULT '',
    company_address TEXT NOT NULL DEFAULT '',
    employer_job_id TEXT NOT NULL DEFAULT '',
    employer_job_id_key TEXT NOT NULL DEFAULT '',
    jd TEXT NOT NULL DEFAULT '',
    jd_status TEXT NOT NULL DEFAULT 'MISSING',
    apply_url TEXT NOT NULL DEFAULT '',
    easy_apply INTEGER NOT NULL DEFAULT 0,
    needs_review INTEGER NOT NULL DEFAULT 0,
    review_reason TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sources (
    source TEXT NOT NULL,
    source_id TEXT NOT NULL,
    job_id TEXT NOT NULL,
    source_url TEXT NOT NULL DEFAULT '',
    apply_url TEXT NOT NULL DEFAULT '',
    apply_key TEXT NOT NULL DEFAULT '',
    easy_apply INTEGER NOT NULL DEFAULT 0,
    employer_job_id TEXT NOT NULL DEFAULT '',
    imported_at TEXT NOT NULL,
    PRIMARY KEY (source, source_id),
    FOREIGN KEY (job_id) REFERENCES jobs(job_id)
);
CREATE INDEX IF NOT EXISTS idx_sources_apply ON sources(apply_key);
CREATE INDEX IF NOT EXISTS idx_sources_job ON sources(job_id);
CREATE INDEX IF NOT EXISTS idx_jobs_employer ON jobs(company_key, employer_job_id_key);
CREATE INDEX IF NOT EXISTS idx_jobs_title ON jobs(title_key);
"""


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _line(value):
    """Collapse whitespace in single-line fields."""
    if value is None:
        return ""
    if not isinstance(value, str):
        value = str(value)
    return re.sub(r"\s+", " ", value).strip()


def _text(value):
    """Trim ends and preserve description line breaks."""
    if value is None:
        return ""
    if not isinstance(value, str):
        value = str(value)
    return value.strip()


def _norm(value):
    return re.sub(r"\s+", " ", _line(value)).casefold()


def _as_bool(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value).strip().casefold() in {"1", "true", "yes", "y", "easy apply", "easily apply"}


def normalize_url(url):
    """Normalize scheme and host. Strip fragments and tracking parameters."""
    url = _line(url)
    if not url:
        return ""
    if "://" not in url:
        url = "https://" + url
    try:
        parts = urlsplit(url)
    except ValueError:
        return url.casefold()
    host = (parts.hostname or "").casefold()
    if host.startswith("www."):
        host = host[4:]
    path = re.sub(r"/+", "/", parts.path or "/")
    if path != "/":
        path = path.rstrip("/")
    query = sorted(
        (key.lower(), value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if key.lower() not in TRACKING_PARAMS
    )
    return urlunsplit(("https", host, path, urlencode(query), ""))


def is_job_specific_url(url):
    """Identify job-specific URLs."""
    normalized = normalize_url(url)
    if not normalized:
        return False
    try:
        parts = urlsplit(normalized)
    except ValueError:
        return False
    path = parts.path or "/"
    segments = [segment for segment in path.split("/") if segment]
    if not segments:
        return False
    last = segments[-1].casefold()
    if last in _GENERIC_SEGMENTS:
        return False
    if re.search(r"/(?:jobs?|careers?|job-search|jobsearch)/search(?:/|$)", path, re.I):
        return False
    if re.search(r"(?:^|/)q-[^/]*$|jobs?\.html?$|job-search", last, re.I):
        return False
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    if any(key in _QUERY_ID_KEYS and value for key, value in query.items()):
        return True
    if re.search(r"\d{3,}", last):
        return True
    if re.search(r"[a-z]{2,}-[a-z0-9-]{3,}", last):
        return True
    if len(segments) >= 2 and re.fullmatch(r"\d{3,}", segments[-2]):
        return True
    return False


class JobStore:
    """Job repository with configurable path and automatic schema creation."""

    def __init__(self, path):
        self.path = ":memory:" if str(path) == ":memory:" else str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.path)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        with self._conn:
            self._conn.executescript(SCHEMA)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False

    def close(self):
        conn = getattr(self, "_conn", None)
        if conn is not None:
            conn.close()
            self._conn = None

    def _require_conn(self):
        if getattr(self, "_conn", None) is None:
            raise RuntimeError("JobStore closed")

    def _prepare(self, record):
        if not isinstance(record, dict):
            raise TypeError("record must be a dictionary")
        source = _norm(record.get("source"))
        source_id = _line(record.get("source_id"))
        if not source:
            raise ValueError("record Missing source")
        if not source_id:
            raise ValueError("record Missing source_id")
        source_url = _line(record.get("source_url"))
        apply_url = _line(record.get("apply_url"))
        easy_apply = _as_bool(record.get("easy_apply"))
        # Easy Apply 的申请入口就是平台职位页，保留平台原始链接。
        if easy_apply and source_url:
            apply_url = source_url
        jd = _text(record.get("jd"))
        company = _line(record.get("company"))
        title = _line(record.get("title"))
        location = _line(record.get("location"))
        company_address = _line(record.get("company_address"))
        employer_job_id = _line(record.get("employer_job_id"))
        return {
            "source": source,
            "source_id": source_id,
            "source_url": source_url,
            "apply_url": apply_url,
            "apply_key": normalize_url(apply_url) if is_job_specific_url(apply_url) else "",
            "easy_apply": easy_apply,
            "company": company,
            "company_key": _norm(company),
            "title": title,
            "title_key": _norm(title),
            "location": location,
            "company_address": company_address,
            "employer_job_id": employer_job_id,
            "employer_job_id_key": _norm(employer_job_id),
            "jd": jd,
            "jd_status": "COMPLETE" if jd else "MISSING",
        }

    def upsert(self, record):
        """Upsert a job and return its stable local ID."""
        self._require_conn()
        rec = self._prepare(record)
        now = _now()
        with self._conn:
            row = self._conn.execute(
                "SELECT job_id FROM sources WHERE source = ? AND source_id = ?",
                (rec["source"], rec["source_id"]),
            ).fetchone()
            if row is not None:
                job_id = row["job_id"]
                self._merge_job(job_id, rec, now, fill_only=False)
                self._write_source(job_id, rec, now)
                self._refresh_job_links(job_id, now)
                return job_id

            target, conflict = self._find_candidate(rec)
            if target is not None:
                self._merge_job(target, rec, now, fill_only=True)
                self._write_source(target, rec, now)
                self._refresh_job_links(target, now)
                return target

            job_id = "job-" + uuid.uuid4().hex[:12]
            self._insert_job(job_id, rec, now, needs_review=conflict is not None)
            self._write_source(job_id, rec, now)
            self._refresh_job_links(job_id, now)
            if conflict is not None:
                reason = "Merge conflict: ID or URL matched but company or title differs. Kept separately for review"
                self._mark_review(conflict, reason)
                self._mark_review(job_id, reason)
            return job_id

    def _pick_candidate(self, rows, rec, require_company=False):
        conflict = None
        for row in rows:
            if require_company and rec["company_key"] and row["company_key"] != rec["company_key"]:
                conflict = conflict or row["job_id"]
                continue
            # 不同的非空雇主招聘编号优先于相同的申请链接，不能据此合并。
            row_employer = row["employer_job_id_key"] or ""
            if (
                rec["employer_job_id_key"]
                and row_employer
                and row_employer != rec["employer_job_id_key"]
            ):
                conflict = conflict or row["job_id"]
                continue
            if row["title_key"] and rec["title_key"] and row["title_key"] != rec["title_key"]:
                conflict = conflict or row["job_id"]
                continue
            return row["job_id"], None
        return None, conflict

    def _find_candidate(self, rec):
        """Return (mergeable job_id, conflicting job_id), At most one is populated."""
        if rec["employer_job_id_key"] and rec["company_key"]:
            rows = self._conn.execute(
                "SELECT job_id, title_key, company_key, employer_job_id_key FROM jobs "
                "WHERE employer_job_id_key = ? AND company_key = ?",
                (rec["employer_job_id_key"], rec["company_key"]),
            ).fetchall()
            target, conflict = self._pick_candidate(rows, rec)
            if target is not None or conflict is not None:
                return target, conflict
        if rec["apply_key"]:
            rows = self._conn.execute(
                "SELECT DISTINCT j.job_id, j.title_key, j.company_key, j.employer_job_id_key "
                "FROM sources s "
                "JOIN jobs j ON j.job_id = s.job_id WHERE s.apply_key = ?",
                (rec["apply_key"],),
            ).fetchall()
            return self._pick_candidate(rows, rec, require_company=True)
        return None, None

    def _insert_job(self, job_id, rec, now, needs_review):
        self._conn.execute(
            """INSERT INTO jobs (
                job_id, company, company_key, title, title_key, location,
                company_address, employer_job_id, employer_job_id_key, jd,
                jd_status, apply_url, easy_apply, needs_review, review_reason,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                job_id, rec["company"], rec["company_key"], rec["title"], rec["title_key"],
                rec["location"], rec["company_address"], rec["employer_job_id"],
                rec["employer_job_id_key"], rec["jd"], rec["jd_status"], rec["apply_url"],
                1 if rec["easy_apply"] else 0, 1 if needs_review else 0, "", now, now,
            ),
        )

    def _merge_job(self, job_id, rec, now, fill_only):
        row = self._conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        if row is None:
            raise KeyError(job_id)

        def choose(field, new_value):
            old = row[field] or ""
            if fill_only:
                return new_value if (not old and new_value) else old
            return new_value if new_value else old

        company = choose("company", rec["company"])
        title = choose("title", rec["title"])
        location = choose("location", rec["location"])
        company_address = choose("company_address", rec["company_address"])
        employer_job_id = choose("employer_job_id", rec["employer_job_id"])
        if fill_only:
            jd = rec["jd"] if (not (row["jd"] or "") and rec["jd"]) else row["jd"]
        else:
            jd = rec["jd"] if rec["jd"] else row["jd"]
        jd_status = "COMPLETE" if (jd or "").strip() else "MISSING"
        easy_apply = 1 if (row["easy_apply"] or rec["easy_apply"]) else 0
        self._conn.execute(
            """UPDATE jobs SET company = ?, company_key = ?, title = ?, title_key = ?,
                location = ?, company_address = ?, employer_job_id = ?,
                employer_job_id_key = ?, jd = ?, jd_status = ?, easy_apply = ?,
                updated_at = ? WHERE job_id = ?""",
            (
                company, _norm(company), title, _norm(title), location, company_address,
                employer_job_id, _norm(employer_job_id), jd, jd_status, easy_apply,
                now, job_id,
            ),
        )

    def _write_source(self, job_id, rec, now):
        row = self._conn.execute(
            "SELECT * FROM sources WHERE source = ? AND source_id = ?",
            (rec["source"], rec["source_id"]),
        ).fetchone()
        if row is None:
            self._conn.execute(
                """INSERT INTO sources (
                    source, source_id, job_id, source_url, apply_url, apply_key,
                    easy_apply, employer_job_id, imported_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    rec["source"], rec["source_id"], job_id, rec["source_url"],
                    rec["apply_url"], rec["apply_key"], 1 if rec["easy_apply"] else 0,
                    rec["employer_job_id"], now,
                ),
            )
            return
        source_url = rec["source_url"] or row["source_url"]
        apply_url = rec["apply_url"] or row["apply_url"]
        employer_job_id = rec["employer_job_id"] or row["employer_job_id"]
        self._conn.execute(
            """UPDATE sources SET job_id = ?, source_url = ?, apply_url = ?,
                apply_key = ?, easy_apply = ?, employer_job_id = ?, imported_at = ?
                WHERE source = ? AND source_id = ?""",
            (
                job_id, source_url, apply_url,
                normalize_url(apply_url) if is_job_specific_url(apply_url) else "",
                1 if rec["easy_apply"] else 0, employer_job_id, now,
                rec["source"], rec["source_id"],
            ),
        )

    def _refresh_job_links(self, job_id, now):
        rows = self._conn.execute(
            "SELECT source_url, apply_url, easy_apply FROM sources WHERE job_id = ? "
            "ORDER BY easy_apply ASC, imported_at ASC, source ASC",
            (job_id,),
        ).fetchall()
        apply_url = ""
        easy_apply = 0
        for row in rows:
            if row["easy_apply"]:
                easy_apply = 1
            if not apply_url and row["apply_url"]:
                apply_url = row["apply_url"]
        self._conn.execute(
            "UPDATE jobs SET apply_url = ?, easy_apply = ?, updated_at = ? WHERE job_id = ?",
            (apply_url, easy_apply, now, job_id),
        )

    def _mark_review(self, job_id, reason):
        row = self._conn.execute(
            "SELECT review_reason FROM jobs WHERE job_id = ?", (job_id,)
        ).fetchone()
        if row is None:
            return
        old = row["review_reason"] or ""
        if reason in old:
            new_reason = old
        elif old:
            new_reason = old + "; " + reason
        else:
            new_reason = reason
        self._conn.execute(
            "UPDATE jobs SET needs_review = 1, review_reason = ? WHERE job_id = ?",
            (new_reason[:2000], job_id),
        )

    def get(self, job_id):
        """Return a merged job with sources or None."""
        self._require_conn()
        row = self._conn.execute(
            """SELECT job_id, company, title, location, company_address,
                employer_job_id, jd, jd_status, apply_url, easy_apply,
                needs_review, review_reason, created_at, updated_at
            FROM jobs WHERE job_id = ?""",
            (job_id,),
        ).fetchone()
        if row is None:
            return None
        job = dict(row)
        job["easy_apply"] = bool(job["easy_apply"])
        job["needs_review"] = bool(job["needs_review"])
        sources = []
        for source_row in self._conn.execute(
            """SELECT source, source_id, source_url, apply_url, easy_apply,
                employer_job_id, imported_at
            FROM sources WHERE job_id = ? ORDER BY imported_at ASC, source ASC""",
            (job_id,),
        ):
            item = dict(source_row)
            item["easy_apply"] = bool(item["easy_apply"])
            sources.append(item)
        job["sources"] = sources
        return job

    def get_by_source(self, source, source_id):
        self._require_conn()
        row = self._conn.execute(
            "SELECT job_id FROM sources WHERE source = ? AND source_id = ?",
            (_norm(source), _line(source_id)),
        ).fetchone()
        return None if row is None else self.get(row["job_id"])
