"""Offline job library. Source data and user corrections are kept separately."""
from pathlib import Path
import json
import sqlite3
from urllib.parse import urlsplit
from job_store import JobStore, _now
from search_sites import SITES, parse_post, valid_id
from mail_import import parse_eml, _extract_job_ref, is_recommendation_heading
from screening import screen

DATABASE = Path(__file__).resolve().parent / "data" / "jobs.sqlite3"
BRANDS = {"linkedin": "LinkedIn", "seek": "SEEK", "indeed": "Indeed", "manual": "Manual"}
FIELDS = ("title", "company", "location", "company_address", "apply_url", "jd")
STATUSES = ("Not applied", "Applied", "Interview", "Rejected", "Archived")


def domain(url):
    if not url or any(c.isspace() or ord(c)<32 or c=="\\" for c in url):
        return ""
    try:
        parts = urlsplit(url)
        if parts.scheme != "https" or parts.username is not None or parts.port not in (None,443):
            return ""
        return (parts.hostname or "").encode("idna").decode()
    except (ValueError, UnicodeError):
        return ""


SOURCE_FILTERS = ("All sources", *BRANDS.values(), "Multiple sources", "Single source")


def job_links(job, preferred=""):
    """Build the dropdown from individual sources, retaining distinct links."""
    links = {}
    rows = sorted(job["sources"], key=lambda s: BRANDS.get(s["source"]) != preferred)
    for field, label in (("source_url", "Original post"), ("apply_url", "Apply")):
        for n, row in enumerate(rows, 1):
            url = row.get(field)
            if field == "source_url" and not url and valid_id(row["source"], row.get("source_id")):
                url = SITES[row["source"]][1].format(row["source_id"])
            if url and url not in links.values():
                brand = BRANDS.get(row["source"], row["source"])
                kind = "Easy Apply" if field == "source_url" and row.get("easy_apply") else label
                links[f"{n} {brand} · {kind}"] = url
    url = job.get("apply_url")
    if url and url not in links.values():
        links["Application link"] = url
    return links


class Library(JobStore):
    def __init__(self, path=DATABASE):
        super().__init__(path)
        with self._conn:
            self._conn.execute("""CREATE TABLE IF NOT EXISTS edits(
                job_id TEXT PRIMARY KEY REFERENCES jobs(job_id), changes TEXT NOT NULL DEFAULT '{}',
                stage TEXT NOT NULL DEFAULT 'Not applied')""")
            self._conn.execute("""CREATE TABLE IF NOT EXISTS jd_pages(
                job_id TEXT PRIMARY KEY REFERENCES jobs(job_id), page TEXT NOT NULL,
                preview TEXT NOT NULL, fetched TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")
            self._conn.execute("""CREATE TABLE IF NOT EXISTS deleted_jobs(
                job_id TEXT PRIMARY KEY,
                deleted_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")
            self._conn.execute("""CREATE TRIGGER IF NOT EXISTS jobs_prevent_active_delete
                BEFORE DELETE ON jobs
                WHEN NOT EXISTS (SELECT 1 FROM deleted_jobs WHERE job_id=OLD.job_id)
                BEGIN
                    SELECT RAISE(ABORT, 'Only trashed jobs can be permanently deleted');
                END""")
            self._conn.execute("""CREATE TRIGGER IF NOT EXISTS jobs_cleanup_deleted_mark
                AFTER DELETE ON jobs
                BEGIN
                    DELETE FROM deleted_jobs WHERE job_id=OLD.job_id;
                END""")

    @staticmethod
    def _job_ids(job_ids):
        if job_ids is None:
            return []
        if isinstance(job_ids, str):
            job_ids = [job_ids]
        return list(dict.fromkeys(jid for jid in job_ids if jid is not None))

    @staticmethod
    def _marks(values):
        return ",".join("?" for _ in values)

    def _is_deleted(self, job_id):
        return self._conn.execute(
            "SELECT 1 FROM deleted_jobs WHERE job_id=?", (job_id,)).fetchone() is not None

    def _job_states(self, ids, require_deleted=None):
        rows = self._conn.execute(
            "SELECT j.job_id,d.job_id FROM jobs j "
            "LEFT JOIN deleted_jobs d ON d.job_id=j.job_id "
            f"WHERE j.job_id IN ({self._marks(ids)})", ids)
        states = {r[0]: r[1] is not None for r in rows}
        for jid in ids:
            if jid not in states:
                raise KeyError(jid)
        if require_deleted is not None and any(not states[jid] for jid in ids):
            raise ValueError(require_deleted)
        return states

    def get(self, job_id):
        job = super().get(job_id)
        if job is not None:
            job["deleted"] = self._is_deleted(job_id)
        return job

    def ids(self, include_deleted=False):
        if include_deleted:
            rows = self._conn.execute(
                "SELECT job_id,title FROM jobs ORDER BY updated_at DESC")
        else:
            rows = self._conn.execute(
                "SELECT j.job_id,j.title FROM jobs j "
                "LEFT JOIN deleted_jobs d ON d.job_id=j.job_id "
                "WHERE d.job_id IS NULL ORDER BY j.updated_at DESC")
        return [r[0] for r in rows if not is_recommendation_heading(r[1])]

    def deleted_ids(self):
        rows = self._conn.execute(
            "SELECT j.job_id,j.title FROM jobs j "
            "JOIN deleted_jobs d ON d.job_id=j.job_id "
            "ORDER BY j.updated_at DESC")
        return [r[0] for r in rows if not is_recommendation_heading(r[1])]

    def trash_ids(self):
        return self.deleted_ids()

    def _clean_queue_refs(self, job_ids):
        remove = set(job_ids)
        if not remove:
            return
        exists = self._conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='jd_batch'").fetchone()
        if not exists:
            return
        columns = {r[1] for r in self._conn.execute("PRAGMA table_info(jd_batch)")}
        if "ids" not in columns:
            return
        key = "singleton" if "singleton" in columns else "rowid"
        rows = self._conn.execute(f"SELECT {key},ids FROM jd_batch").fetchall()
        for row in rows:
            try:
                current = json.loads(row[1])
            except (TypeError, ValueError):
                continue
            if not isinstance(current, list):
                continue
            kept = [jid for jid in current if jid not in remove]
            if len(kept) != len(current):
                self._conn.execute(
                    f"UPDATE jd_batch SET ids=? WHERE {key}=?",
                    (json.dumps(kept), row[0]))

    def soft_delete(self, job_ids):
        """Move jobs to trash and retain edits, stage and descriptions."""
        ids = self._job_ids(job_ids)
        if not ids:
            return 0
        with self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            states = self._job_states(ids)
            added = [jid for jid in ids if not states[jid]]
            self._conn.executemany(
                "INSERT INTO deleted_jobs(job_id) VALUES (?)",
                [(jid,) for jid in added])
            self._clean_queue_refs(ids)
        return len(added)

    def trash(self, job_ids):
        return self.soft_delete(job_ids)

    def delete(self, job_ids):
        return self.soft_delete(job_ids)

    def restore(self, job_ids):
        """Restore jobs with edits and progress intact."""
        ids = self._job_ids(job_ids)
        if not ids:
            return 0
        marks = self._marks(ids)
        with self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            self._job_states(ids, require_deleted="Only trashed jobs can be restored")
            self._conn.execute(
                f"DELETE FROM deleted_jobs WHERE job_id IN ({marks})", ids)
        return len(ids)

    def purge(self, job_ids):
        """Delete trashed jobs and associated records only."""
        ids = self._job_ids(job_ids)
        if not ids:
            return 0
        marks = self._marks(ids)
        with self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            self._job_states(ids, require_deleted="Move jobs to trash before deleting permanently")
            self._clean_queue_refs(ids)
            for table in ("jd_pages", "edits", "sources", "jobs", "deleted_jobs"):
                self._conn.execute(
                    f"DELETE FROM {table} WHERE job_id IN ({marks})", ids)
        return len(ids)

    def permanent_delete(self, job_ids):
        return self.purge(job_ids)

    def delete_permanently(self, job_ids):
        return self.purge(job_ids)

    def hard_delete(self, job_ids):
        return self.purge(job_ids)

    def detail(self, jid):
        job = self.get(jid)
        if job is None:
            raise KeyError(jid)
        row = self._conn.execute("SELECT changes,stage FROM edits WHERE job_id=?", (jid,)).fetchone()
        changes = json.loads(row[0]) if row else {}
        job.update(changes)
        source=self._conn.execute("SELECT page,preview FROM jd_pages WHERE job_id=?",(jid,)).fetchone()
        if source:
            job["jd_page"],job["jd_preview"]=source
        job["stage"] = row[1] if row else STATUSES[0]
        job["brands"] = list(dict.fromkeys(BRANDS.get(s["source"],s["source"]) for s in job["sources"]))
        job["jd_label"] = "Confirmed" if changes.get("jd") and not changes.get("draft") else ("Excerpt" if job["jd"] else "Missing")
        if job.get("jd_preview") and job["jd_label"]!="Confirmed":
            job["jd_label"]="Pending"
        job["analysis"] = screen(job)
        job["review"] = job["needs_review"] or job["analysis"]["needs_review"]
        job["deleted"] = self._is_deleted(jid)
        return job

    def attach_post(self, jid, url):
        """Bind only a new source, never move an existing source between jobs."""
        site, sid, canonical = parse_post(url)
        with self._conn:
            if not self.get(jid) or self._is_deleted(jid):
                raise ValueError("Job missing or deleted.")
            owner = self.get_by_source(site, sid)
            if owner:
                if owner["job_id"] == jid:
                    return False
                raise ValueError("This post belongs to another job. No records changed.")
            now = _now()
            self._conn.execute(
                "INSERT INTO sources (source,source_id,job_id,source_url,imported_at) VALUES (?,?,?,?,?)",
                (site, sid, jid, canonical, now),
            )
            self._refresh_job_links(jid, now)
        return True

    def stage_description(self,jid,candidate,url):
        job=self.detail(jid)
        if job.get("deleted"):
            raise ValueError("Cannot fetch or edit descriptions for deleted jobs.")
        from job_description import validate,public_url
        validate(candidate,job)
        page=public_url(url)
        if not page or job["jd_label"]=="Confirmed" or not candidate.title or not candidate.company:
            raise ValueError("Cannot safely match the employer page.")
        with self._conn:
            self._conn.execute("INSERT OR REPLACE INTO jd_pages(job_id,page,preview) VALUES (?,?,?)",
                               (jid,page,candidate.body))

    def confirm_description(self,job,candidate,page):
        jid=job["job_id"]
        with self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            current=self.detail(jid)
            if current.get("deleted"):
                raise ValueError("Cannot fetch or edit descriptions for deleted jobs.")
            if any(job[k]!=current[k] for k in (*FIELDS,"jd_label","updated_at")):
                raise ValueError("Job changed during preview. Reopen it.")
            from job_description import validate
            validate(candidate,current)
            old=self._conn.execute("SELECT changes FROM edits WHERE job_id=?",(jid,)).fetchone()
            changes=json.loads(old[0]) if old else {}
            changes.pop("draft",None)
            changes.update(jd=candidate.body,jd_origin=candidate.origin+(" · "+domain(page) if page else ""))
            self._conn.execute("""INSERT INTO edits(job_id,changes) VALUES(?,?)
                ON CONFLICT(job_id) DO UPDATE SET changes=excluded.changes""",
                (jid,json.dumps(changes,ensure_ascii=False)))
            self._conn.execute("DELETE FROM jd_pages WHERE job_id=?",(jid,))
            if page:
                self._conn.execute("INSERT INTO jd_pages(job_id,page,preview) VALUES (?,?,'')",(jid,page))

    def stage(self, jid, value):
        self.stage_many([jid], value)

    def stage_many(self, ids, value):
        if value not in STATUSES:
            raise ValueError("Unknown application status")
        ids = self._job_ids(ids)
        if not ids:
            return
        with self._conn:
            if not self._conn.in_transaction:
                self._conn.execute("BEGIN IMMEDIATE")
            if any(self._job_states(ids).values()):
                raise ValueError("Cannot update a deleted job")
            self._conn.executemany("""INSERT INTO edits(job_id,stage) VALUES (?,?)
                ON CONFLICT(job_id) DO UPDATE SET stage=excluded.stage""", [(jid,value) for jid in ids])

    def save(self, jid, data, confirmed, url="", jd_origin=""):
        values = {k: data.get(k,"").strip() for k in FIELDS}
        if not values["title"]:
            raise ValueError("Enter a job title.")
        if values["apply_url"] and not domain(values["apply_url"]):
            raise ValueError("Enter a valid HTTPS application URL.")
        if confirmed and not values["jd"]:
            raise ValueError("Paste the full description before confirming.")
        adding = not jid
        if not jid:
            url = url.strip()
            if not domain(url):
                raise ValueError("Enter the original HTTPS posting URL.")
            source, sid = _extract_job_ref(url) or ("manual", url)
            existing = self.get_by_source(source,sid)
            if existing:
                if existing.get("deleted"):
                    raise ValueError("Restore this job from Trash before editing.")
                raise ValueError("This job already exists. Edit it in the library.")
            jid = self.upsert(dict(values,source=source,source_id=sid,source_url=url))
        raw = self.get(jid)
        if raw is None:
            raise KeyError(jid)
        if raw.get("deleted"):
            raise ValueError("Cannot edit a deleted job.")
        # Keep unverified pasted text as a draft, never infer completeness from length.
        changes = {k:v for k,v in values.items() if k!="jd" and v!=raw[k]}
        if adding and len(raw["sources"])>1:
            # A new source must not silently replace earlier user corrections.
            previous=self._conn.execute("SELECT changes FROM edits WHERE job_id=?",(jid,)).fetchone()
            changes=json.loads(previous[0]) if previous else {}
            if not confirmed or (changes.get("jd") and not changes.get("draft")):
                return jid
            changes.pop("draft",None)
        if confirmed:
            changes["jd"] = values["jd"]
            if jd_origin:
                changes["jd_origin"]=jd_origin
            elif not adding:
                old=self.detail(jid)
                if old["jd"]==values["jd"] and old.get("jd_origin"):
                    changes["jd_origin"]=old["jd_origin"]
        elif values["jd"] != raw["jd"]:
            changes["jd"] = values["jd"]
            changes["draft"] = True
        with self._conn:
            self._conn.execute("""INSERT INTO edits(job_id,changes) VALUES (?,?)
                ON CONFLICT(job_id) DO UPDATE SET changes=excluded.changes""",
                (jid,json.dumps(changes,ensure_ascii=False)))
        return jid


def import_files(paths, path=DATABASE):
    notes = []
    with Library(path) as db:
        before = set(db.ids(include_deleted=True))
        hits = 0
        touched = set()
        for file in map(Path, paths):
            try:
                if file.suffix.lower() != ".eml" or file.stat().st_size > 20*1024*1024:
                    notes.append(file.name+"  ·  Invalid format or larger than 20 MB")
                    continue
                parsed = parse_eml(file.read_bytes(),"auto")
                notes.append(f"{file.name}  ·  Detected {len(parsed)} records")
                notes.extend("    "+d["message"] for d in parsed.diagnostics)
                for rec in parsed:
                    try:
                        touched.add(db.upsert(rec))
                        hits += 1
                    except (ValueError,sqlite3.IntegrityError):
                        notes.append("    Skipped a malformed job")
            except (OSError,ValueError,LookupError,RecursionError) as exc:
                notes.append(f"{file.name}  ·  Could not read or parse ({type(exc).__name__})")
    added = len(touched-before)
    return f"Added {added}   ·   Updated or merged {hits-added}   ·   Saved {hits} records", notes


def matches(job, query="", source="All sources", result="All jobs", stage="All stages",
            include_deleted=False, include_archived=False):
    if job.get("deleted") and not include_deleted:
        return False
    a=job["analysis"]
    if source == "Multiple sources":
        if len(job["brands"]) < 2:
            return False
    elif source == "Single source":
        if len(job["brands"]) != 1:
            return False
    elif source != "All sources" and source not in job["brands"]:
        return False
    if stage=="All stages":
        if job["stage"]=="Archived" and not include_archived:
            return False
    elif stage!=job["stage"]:
        return False
    labels={"All jobs", a["decision"]}
    if job["jd_label"]!="Confirmed": labels.add("Incomplete JD")
    if job["jd_label"]=="Pending": labels.add("Pending")
    if job["review"]: labels.add("Review")
    text=" ".join([job["title"],job["company"],job["location"],a["location"]["detail"],a["identity"]])
    return result in labels and query.strip().casefold() in text.casefold()
