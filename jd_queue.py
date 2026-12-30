"""Pure JD queue operations on Library.detail records."""


def _eligible(job):
    return job["stage"] == "Not applied" and job["jd_label"] != "Confirmed"


def plan(jobs, include_skipped=False):
    """Group by priority while preserving display order."""
    pending, kept, uncertain, skipped = [], [], [], []
    seen = set()
    for job in jobs:
        jid = job["job_id"]
        if jid in seen or not _eligible(job):
            continue
        seen.add(jid)
        decision = job["analysis"]["decision"]
        if decision == "Skip":
            if include_skipped:
                skipped.append(jid)
        elif job["jd_label"] == "Pending":
            pending.append(jid)
        elif decision == "Keep":
            kept.append(jid)
        else:
            uncertain.append(jid)
    return pending + kept + uncertain + skipped


def remaining(ids, jobs):
    """Restore pending jobs in saved order without sorting."""
    available = {job["job_id"] for job in jobs if _eligible(job)}
    return [jid for jid in dict.fromkeys(ids) if jid in available]
