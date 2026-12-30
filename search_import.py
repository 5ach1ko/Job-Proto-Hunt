"""Import job search results from the local browser-extension worker."""
from __future__ import annotations

import job_store
from job_store import normalize_url

from search_sites import SITES, valid_id

MAX_TITLE_LENGTH = 300
MAX_COMPANY_LENGTH = 300
MAX_LOCATION_LENGTH = 300

_JOB_FIELDS = ("title", "company", "location", "company_address", "apply_url", "jd")


def _line(value, label, limit, required=False):
    if not isinstance(value, str):
        raise ValueError(label + " invalid")
    value = " ".join(value.split())
    if len(value) > limit:
        raise ValueError(label + " too long")
    if required and not value:
        raise ValueError(label + " required")
    return value


def _parse_item(item):
    if not isinstance(item, dict):
        raise ValueError("Invalid job data")
    source_id = item.get("id")
    source = item.get("source", "linkedin")
    if not valid_id(source, source_id):
        raise ValueError("Invalid posting ID")
    title = _line(item.get("title"), "Job title", MAX_TITLE_LENGTH, required=True)
    company = _line(item.get("company", ""), "Company name", MAX_COMPANY_LENGTH)
    location = _line(item.get("location", ""), "Location", MAX_LOCATION_LENGTH)
    body = item.get("body", "")
    if not isinstance(body, str):
        raise ValueError("Invalid description")
    closed = item.get("closed", False)
    easy_apply = item.get("easyApply", False)
    if type(closed) is not bool:
        raise ValueError("Invalid closed flag")
    if type(easy_apply) is not bool:
        raise ValueError("Invalid Easy Apply flag")
    return {
        "source": source,
        "id": source_id,
        "title": title,
        "company": company,
        "location": location,
        "body": body,
        "closed": closed,
        "easyApply": easy_apply,
    }


def _valid_body(raw):
    text = raw.strip()
    if not text:
        return ""
    try:
        from job_description import check_body
        return check_body(text)
    except ValueError:
        return ""


def _base_record(data, canonical, body):
    return {
        "source": data["source"],
        "source_id": data["id"],
        "source_url": canonical,
        "apply_url": "",
        "company": data["company"],
        "title": data["title"],
        "location": data["location"],
        "company_address": "",
        "jd": body,
        "easy_apply": data["easyApply"],
        "employer_job_id": "",
    }


def _merge_record(raw, data, canonical, body):
    # Application URLs and Easy Apply belong to a single posting, never to its siblings.
    prior = next((s for s in raw["sources"] if s["source"] == data["source"]
                  and s["source_id"] == data["id"]), {})
    return {
        "source": data["source"],
        "source_id": data["id"],
        "source_url": canonical,
        "apply_url": prior.get("apply_url") or "",
        "company": raw.get("company") or data["company"],
        "title": raw.get("title") or data["title"],
        "location": raw.get("location") or data["location"],
        "company_address": raw.get("company_address") or "",
        "jd": body,
        "easy_apply": bool(prior.get("easy_apply") or data["easyApply"]),
        "employer_job_id": prior.get("employer_job_id") or "",
    }


def _has_jd(job):
    return bool(
        job.get("jd_label") != "Missing"
        or job.get("jd_preview")
        or job.get("draft")
        or (job.get("jd") or "").strip()
    )


def _sync_source(db, job_id, data, canonical):
    raw = db.get(job_id)
    if raw is None:
        raise KeyError(job_id)
    return db.upsert(_merge_record(raw, data, canonical, ""))


def _confirm_jd(db, job_id, body, source):
    current = db.detail(job_id)
    values = {key: current.get(key, "") for key in _JOB_FIELDS}
    values["jd"] = body
    db.save(job_id, values, True, jd_origin=SITES[source][0] + " · Search import")


def _archive(db, job_id):
    db.stage(job_id, "Archived")
    return "archived"


def _existing_by_url(db, canonical):
    row = db._conn.execute(
        "SELECT job_id FROM sources WHERE apply_key=? OR source_url=? "
        "ORDER BY imported_at ASC LIMIT 1",
        (normalize_url(canonical), canonical),
    ).fetchone()
    return row[0] if row else None


def _import_existing(db, job_id, data, body, canonical):
    job = db.detail(job_id)
    if job.get("deleted"):
        return "deleted"
    if job["stage"] != "Not applied":
        with db._conn:
            db._conn.execute(
                "UPDATE jobs SET updated_at=? WHERE job_id=?",
                (job_store._now(), job_id),
            )
        if job["stage"] == "Archived":
            return "archived"
        return "existing"

    if _has_jd(job):
        _sync_source(db, job_id, data, canonical)
        if data["closed"]:
            return _archive(db, job_id)
        return "existing"

    if body:
        raw = db.get(job_id)
        target = db.upsert(_merge_record(raw, data, canonical, body))
        current = db.detail(target)
        if current.get("deleted"):
            return "deleted"
        if current["stage"] == "Archived":
            return "archived"
        if current["stage"] != "Not applied":
            return "existing"
        _confirm_jd(db, target, body, data["source"])
        if data["closed"]:
            return _archive(db, target)
        return "updated"

    _sync_source(db, job_id, data, canonical)
    if data["closed"]:
        return _archive(db, job_id)
    return "partial"


def _import_new(db, data, body, canonical):
    target = db.upsert(_base_record(data, canonical, body))
    job = db.detail(target)
    if job.get("deleted"):
        return "deleted"
    if job["stage"] == "Archived":
        return "archived"
    if job["stage"] != "Not applied":
        return "existing"
    if body:
        _confirm_jd(db, target, body, data["source"])
        if data["closed"]:
            return _archive(db, target)
        return "added"
    if data["closed"]:
        return _archive(db, target)
    return "partial"


def import_item(db, item):
    """Import one search item and return its result status."""
    data = _parse_item(item)
    source_id = data["id"]
    source = data["source"]
    canonical = SITES[source][1].format(source_id)
    body = _valid_body(data["body"]) if source == "linkedin" else data["body"].strip()
    if source != "linkedin" and (not body or len(body) > 150000):
        raise ValueError("Missing or oversized search description")

    existing = db.get_by_source(source, source_id)
    if existing is not None:
        return _import_existing(db, existing["job_id"], data, body, canonical)

    target = _existing_by_url(db, canonical)
    if target is not None:
        if db.detail(target).get("deleted"):
            return "deleted"
        db.attach_post(target, canonical)
        return _import_existing(db, target, data, body, canonical)

    return _import_new(db, data, body, canonical)
