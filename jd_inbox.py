"""Offline LinkedIn batch targets, old JD previews and confirmed auto captures."""
import json
import re

import jd_queue
from job_description import START, check_body, clean
from linkedin_import import permalink
from mail_import import is_recommendation_heading


def _first_sid(job):
    for source in job.get("sources", ()):
        sid = source.get("source_id")
        if (source.get("source") == "linkedin" and isinstance(sid, str)
                and sid.isascii() and sid.isdigit()):
            return sid
    return None


def _available(job):
    return (job["stage"] == "Not applied" and job["jd_label"] != "Confirmed"
            and not job.get("jd_preview") and not job.get("deleted"))


def targets(jobs, include_skipped=False):
    """Preserve the queue's stable ordering and the first eligible source."""
    candidates = []
    ids = {}
    for job in jobs:
        jid = job.get("job_id")
        if not isinstance(jid, str) or not jid.strip() or job.get("draft") or not _available(job):
            continue
        sid = _first_sid(job)
        if sid is not None and jid not in ids:
            ids[jid] = sid
            candidates.append(job)
    return [(jid, ids[jid]) for jid in jd_queue.plan(candidates, include_skipped)]


def refresh_targets(jobs):
    """Return every undelivered LinkedIn job in input order, deduplicated by jid."""
    items = []
    seen = set()
    for job in jobs:
        jid = job.get("job_id")
        if (not isinstance(jid, str) or not jid.strip()
                or job.get("deleted") or job.get("stage") != "Not applied"):
            continue
        sid = _first_sid(job)
        if sid is not None and jid not in seen:
            seen.add(jid)
            items.append((jid, sid))
    return items


# Match whole UI labels so ordinary prose about applying or saving is allowed.
_PAGE_LABELS = (START - {"job description"}) | {
    "easy apply", "apply", "save", "saved", "share", "show more options",
    "apply on company website", "meet the hiring team", "show less", "see less",
    "… less", "... less", "set alert for this job", "job search faster with premium",
    "similar jobs", "more jobs", "recommended jobs", "jobs recommended for you",
    "jobs you may be interested in", "jobs you may like", "top job picks for you",
    "people also viewed", "people who viewed this job also viewed",
    "Similar jobs", "Recommended jobs", "Show less", "Easy Apply",
}
_NAVIGATION = {"home", "my network", "jobs", "messaging", "notifications", "for business"}
_PAGE_TEXT = re.compile(
    r"^about the job\s*[:：]|\b(?:set alert for similar jobs|"
    r"see how you compare to (?:other applicants|others who clicked apply)|"
    r"home my network jobs messaging notifications|apply save|save apply|"
    r"promoted by hirer|responses managed off linkedin)\b", re.I
)
_UI_LABEL = (r"(?:easy\s+apply|apply\s+on\s+company\s+website|"
             r"show\s+more\s+options|apply|save|saved|share)")
_UI_COMBO = re.compile(
    r"^\s*" + _UI_LABEL + r"(?:[\s·•|/,;:+-]+" + _UI_LABEL + r")+\s*$", re.I)

# LinkedIn renders recommendation blocks under short headings such as
# "More jobs for you" or "Similar jobs (12)". Match the whole line so ordinary
# prose about similar jobs inside a description is not mistaken for a heading.
_RECOMMENDATION_HEADING = re.compile(
    r"^(?:"
    r"(?:more|other|similar|related|recommended|suggested)\s+jobs?"
    r"(?:\s+(?:for\s+you|like\s+this|near\s+you|you\s+may\s+like))?"
    r"|jobs?\s+(?:similar\s+to\s+.{1,80}|recommended\s+for\s+you|like\s+this|"
    r"near\s+you|you\s+may(?:\s+also)?\s+(?:like|be\s+interested\s+in)|"
    r"you\s+might\s+(?:like|be\s+interested\s+in))"
    r"|top\s+job\s+picks?(?:\s+for\s+you)?"
    r"|recommended\s+(?:jobs?|for\s+you)"
    r"|you\s+may\s+also\s+like"
    r"|people\s+also\s+viewed"
    r"|people\s+who\s+viewed\s+this\s+job\s+also\s+viewed"
    r"|explore\s+(?:similar|related)\s+jobs"
    r"|(?:相似|相关|推荐)职位"
    r")"
    r"(?:\s*[\(\[（【]\s*\d+\s*[\)\]）】])?"
    r"(?:\s*(?:see\s+all|view\s+all|show\s+all|查看全部))?"
    r"[\s:：]*$",
    re.I,
)


def _is_recommendation_heading(key):
    return is_recommendation_heading(key) or bool(_RECOMMENDATION_HEADING.match(key))


def _body(text):
    if not isinstance(text, str) or len(text) > 150000 or "\x00" in text:
        raise ValueError("Provide plain text up to 150,000 characters.")
    body = check_body(clean(text))
    if len(body) < 120:
        raise ValueError("Description under 120 characters.")
    navigation = set()
    for line in body.splitlines():
        key = line.casefold().rstrip("：:  ")
        if key in _NAVIGATION:
            navigation.add(key)
        if (len(navigation) >= 2 or key in _PAGE_LABELS or _is_recommendation_heading(key)
                or _PAGE_TEXT.search(key) or _UI_COMBO.match(key)):
            raise ValueError("Remove headings, controls and other jobs from the description.")
    return body


def stage(db, jid, sid, body):
    """Store a preview only if the current job still matches the batch target."""
    if not isinstance(jid, str) or not jid.strip() or not isinstance(sid, str):
        raise ValueError("Invalid job ID.")
    page = permalink(sid)
    preview = _body(body)
    with db._conn as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            job = db.detail(jid)
        except KeyError:
            raise ValueError("Job missing.") from None
        if not _available(job) or _first_sid(job) != sid:
            raise ValueError("Status or LinkedIn ID mismatch. Preview not saved.")
        # A confirmed page can leave an empty preview after later manual edits.
        conn.execute("""
            INSERT INTO jd_pages(job_id, page, preview) VALUES (?, ?, ?)
            ON CONFLICT(job_id) DO UPDATE SET
                page=excluded.page, preview=excluded.preview, fetched=CURRENT_TIMESTAMP
            WHERE jd_pages.preview=''
        """, (jid, page, preview))


_AUTO_ORIGIN = "LinkedIn Auto-fetch · www.linkedin.com"


def _capturable(job):
    return (job["stage"] == "Not applied" and job.get("jd_label") != "Confirmed"
            and not job.get("jd_preview") and not job.get("draft")
            and not job.get("deleted"))


def _store_confirmed(conn, jid, sid, page, body, changes):
    changes = dict(changes)
    changes.pop("draft", None)
    changes["jd"] = body
    changes["jd_origin"] = _AUTO_ORIGIN
    conn.execute("""INSERT INTO edits(job_id,changes) VALUES (?,?)
        ON CONFLICT(job_id) DO UPDATE SET changes=excluded.changes""",
        (jid, json.dumps(changes, ensure_ascii=False)))
    conn.execute("""INSERT INTO jd_pages(job_id,page,preview) VALUES (?,?,'')
        ON CONFLICT(job_id) DO UPDATE SET
            page=excluded.page, preview='', fetched=CURRENT_TIMESTAMP""",
        (jid, page))


def capture(db, jid, sid, body):
    """Validate an automatic LinkedIn extraction and save it as a confirmed JD."""
    if not isinstance(jid, str) or not jid.strip() or not isinstance(sid, str):
        raise ValueError("Invalid job ID.")
    page = permalink(sid)
    preview = _body(body)
    with db._conn as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            job = db.detail(jid)
        except KeyError:
            raise ValueError("Job missing.") from None
        if not _capturable(job) or _first_sid(job) != sid:
            raise ValueError("Job status, LinkedIn ID or current description blocks automatic saving.")
        row = conn.execute("SELECT changes FROM edits WHERE job_id=?", (jid,)).fetchone()
        try:
            changes = json.loads(row[0]) if row else {}
        except ValueError:
            raise ValueError("Invalid edit history. Not saved.") from None
        if not isinstance(changes, dict):
            raise ValueError("Invalid edit history. Not saved.")
        _store_confirmed(conn, jid, sid, page, preview, changes)


def refresh_snapshot(job):
    """Capture the JD, draft flag and preview state used to guard a refresh."""
    return {
        "jd": job.get("jd") or "",
        "draft": bool(job.get("draft")),
        "jd_page": job.get("jd_page") or "",
        "jd_preview": job.get("jd_preview") or "",
    }


def _refresh_snapshot_matches(job, snapshot):
    return isinstance(snapshot, dict) and snapshot == refresh_snapshot(job)


def refresh_capture(db, jid, sid, body, snapshot):
    """Overwrite an undelivered LinkedIn JD only when its saved state still matches."""
    if not isinstance(jid, str) or not jid.strip() or not isinstance(sid, str):
        raise ValueError("Invalid job ID.")
    page = permalink(sid)
    preview = _body(body)
    with db._conn as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            job = db.detail(jid)
        except KeyError:
            raise ValueError("Job missing.") from None
        if (job.get("deleted") or job.get("stage") != "Not applied"
                or _first_sid(job) != sid):
            raise ValueError("Job status, LinkedIn ID or deletion blocks refresh.")
        if not _refresh_snapshot_matches(job, snapshot):
            raise ValueError("Description, draft or preview changed. Nothing overwritten.")
        row = conn.execute("SELECT changes FROM edits WHERE job_id=?", (jid,)).fetchone()
        try:
            changes = json.loads(row[0]) if row else {}
        except ValueError:
            raise ValueError("Invalid edit history. Not saved.") from None
        if not isinstance(changes, dict):
            raise ValueError("Invalid edit history. Not saved.")
        _store_confirmed(conn, jid, sid, page, preview, changes)


def _legacy_preview(job):
    if (job.get("deleted") or job.get("draft")
            or job.get("stage") != "Not applied"
            or job.get("jd_label") != "Pending"
            or not job.get("jd_preview")):
        return None
    sid = _first_sid(job)
    if sid is None:
        return None
    page = permalink(sid)
    if job.get("jd_page") != page:
        return None
    try:
        body = _body(job.get("jd_preview"))
    except (TypeError, ValueError):
        return None
    return sid, body


def preview_candidates(jobs):
    """Return validated old LinkedIn auto previews in the given filtered jobs."""
    found = []
    seen = set()
    for job in jobs:
        jid = job.get("job_id")
        if not isinstance(jid, str) or not jid.strip() or jid in seen:
            continue
        candidate = _legacy_preview(job)
        if candidate is None:
            continue
        sid, body = candidate
        seen.add(jid)
        found.append((jid, sid, body))
    return found


def confirm_previews(db, jobs):
    """Confirm only the matching old LinkedIn previews, rechecking each atomically."""
    confirmed = []
    for jid, sid, body in preview_candidates(jobs):
        with db._conn as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                current = db.detail(jid)
            except KeyError:
                continue
            candidate = _legacy_preview(current)
            if (candidate is None or candidate[0] != sid or candidate[1] != body
                    or _first_sid(current) != sid):
                continue
            row = conn.execute("SELECT changes FROM edits WHERE job_id=?", (jid,)).fetchone()
            try:
                changes = json.loads(row[0]) if row else {}
            except ValueError:
                continue
            if not isinstance(changes, dict):
                continue
            _store_confirmed(conn, jid, sid, permalink(sid), candidate[1], changes)
        confirmed.append(jid)
    return confirmed


def archive(db, jid, sid):
    """Archive only a matching undelivered LinkedIn job, preserving all other data."""
    if not isinstance(jid, str) or not jid.strip():
        raise ValueError("Invalid job ID.")
    if not isinstance(sid, str) or not (sid.isascii() and sid.isdigit()):
        return False
    with db._conn as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            job = db.detail(jid)
        except KeyError:
            return False
        if (job.get("deleted") or job.get("stage") != "Not applied"
                or _first_sid(job) != sid):
            return False
        conn.execute("""INSERT INTO edits(job_id,stage) VALUES (?,?)
            ON CONFLICT(job_id) DO UPDATE SET stage=excluded.stage""",
            (jid, "Archived"))
        return True
