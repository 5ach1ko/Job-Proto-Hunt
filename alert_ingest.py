"""Incremental offline job alert import. Stores jobs and successful message ID digests."""

from hashlib import sha256

from library import Library
from mail_import import parse_eml

_MAX_BYTES = 20 * 1024 * 1024


def ingest_alerts(path, message_ids, fetch_raw):
    """Newest first. Count jobs for additions and updates, messages otherwise.

    Library.upsert Commit each item separately. Imports merge previous results after interruption.
    """
    result = dict(added=0, updated=0, skipped=0, failed=0, processed=0, notes=[])
    seen = set()
    with Library(path) as db:
        conn = db._conn
        with conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS alert_receipts (
                id_hash TEXT PRIMARY KEY NOT NULL
            ) WITHOUT ROWID""")
        known = {row[0] for row in conn.execute("SELECT job_id FROM jobs")}
        for message_id in reversed(message_ids):
            digest = sha256(message_id.encode("utf-8")).hexdigest()
            if digest in seen or conn.execute(
                "SELECT 1 FROM alert_receipts WHERE id_hash = ?", (digest,)
            ).fetchone():
                result["skipped"] += 1
                continue
            seen.add(digest)

            # 不转发异常或解析器诊断，其中可能含有原始邮件内容。
            reason = "Could not fetch email"
            try:
                raw = fetch_raw(message_id)
                if not isinstance(raw, bytes):
                    reason = "Invalid email data"
                    raise TypeError
                if len(raw) > _MAX_BYTES:
                    reason = "Email exceeds 20 MB"
                    raise ValueError
                reason = "Email parsing failed"
                records = parse_eml(raw, "auto")
                if not records:
                    reason = "No jobs identified"
                    raise ValueError

                reason = "Could not save job"
                for record in records:
                    jid = db.upsert(record)
                    if jid in known:
                        result["updated"] += 1
                    else:
                        known.add(jid)
                        result["added"] += 1
                with conn:
                    conn.execute(
                        "INSERT OR IGNORE INTO alert_receipts(id_hash) VALUES (?)",
                        (digest,),
                    )
            except Exception:
                result["failed"] += 1
                result["notes"].append(reason + ", Retry available.")
                continue
            result["processed"] += 1
    return result

