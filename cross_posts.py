"""Group equivalent postings for display without moving or deleting source records."""
from collections import defaultdict
from itertools import combinations
import re
import unicodedata

from search_sites import SITES


def _normal(text):
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def _key(job):
    if job["jd_label"] != "Confirmed" or job["stage"] == "Archived" or job.get("deleted"):
        return None
    if any(row["source"] not in SITES for row in job["sources"]):
        return None
    company, title, location = (_normal(job[k]) for k in ("company", "title", "location"))
    if not company or not title or company in {"private advertiser", "confidential", "private"}:
        return None
    # Ignore display conventions, but never collapse different suburbs to Melbourne.
    location = re.sub(r"^(hybrid|remote|on-site) work in |\s*\((hybrid|remote|on-site)\)$", "", location)
    location = " ".join(location.replace(",", " ").split())
    location = re.sub(r"\b(victoria|vic)( australia)?$", "vic", location)
    if location in {"", "vic", "australia", "remote"}:
        return None
    return company, title, location


def _phrases(job):
    words = re.findall(r"\w+", _normal(job["jd"]))
    return set(zip(words, words[1:], words[2:], words[3:], words[4:]))


def _same_post(group):
    sites = [site for j in group for site in j["brands"]]
    if len(set(sites)) != len(sites):
        return False  # More than one candidate on one site is ambiguous.
    refs = {_normal(s["employer_job_id"]) for j in group for s in j["sources"]
            if s.get("employer_job_id")}
    if len(refs) > 1:
        return False
    phrases = [_phrases(j) for j in group]
    return all(min(len(a), len(b)) >= 75 and len(a & b) >= .95 * max(len(a), len(b))
               for a, b in combinations(phrases, 2))


def group_posts(jobs):
    """Return a single UI row per unambiguous match, preserving original job IDs."""
    buckets = defaultdict(list)
    for job in jobs.values():
        key = _key(job)
        if key:
            buckets[key].append(job)
    result = dict(jobs)
    for group in buckets.values():
        if len(group) < 2 or not _same_post(group):
            continue
        # Prefer tracked applications over a newly discovered unsubmitted copy.
        priority = {"Interview": 0, "Rejected": 1, "Applied": 2, "Not applied": 3}
        group.sort(key=lambda j: (priority[j["stage"]], "LinkedIn" not in j["brands"], j["created_at"], j["job_id"]))
        primary = group[0]
        combined = dict(primary, sources=[s for j in group for s in j["sources"]],
                        brands=[b for j in group for b in j["brands"]],
                        grouped_ids=tuple(j["job_id"] for j in group),
                        latest_import=max(j["updated_at"] for j in group))
        for job in group[1:]:
            del result[job["job_id"]]
        result[primary["job_id"]] = combined
    return result
