"""Site identities shared by the loopback receiver, diagnostics and library."""
import re
from urllib.parse import parse_qs, urlsplit

# A 1.3.17 receiver only accepts "1". It must reject a SEEK request rather
# than interpreting a numeric SEEK identifier as a LinkedIn job.
PROTOCOLS = {"1": "linkedin", "1-seek": "seek", "1-indeed": "indeed"}
SITES = {
    "linkedin": ("LinkedIn", "https://www.linkedin.com/jobs/view/{}/", r"[0-9]{1,32}"),
    "seek": ("SEEK", "https://au.seek.com/job/{}", r"[0-9]{1,32}"),
    "indeed": ("Indeed", "https://au.indeed.com/viewjob?jk={}", r"[0-9a-f]{16}"),
}


def valid_id(source, value):
    return (isinstance(source, str) and source in SITES and isinstance(value, str)
            and re.fullmatch(SITES[source][2], value) is not None)


def parse_post(url):
    """Resolve a single listing without retaining search terms or tracking data."""
    parts = urlsplit(url.strip())
    if parts.scheme != "https" or parts.port not in (None, 443) or parts.username is not None:
        raise ValueError("Paste an HTTPS job URL.")
    path, host = parts.path.rstrip("/"), parts.hostname
    query = parse_qs(parts.query, keep_blank_values=True)
    ids = []
    if host in ("www.linkedin.com", "linkedin.com", "au.linkedin.com"):
        site = "linkedin"
        match = re.fullmatch(r"/jobs/view/(?:[^/]+-)?([0-9]+)", path)
        if match:
            ids = [match[1]]
        elif path in ("/jobs/search", "/jobs/search-results"):
            ids = query.get("currentJobId", [])
    elif host in ("au.seek.com", "www.seek.com.au", "seek.com.au"):
        site = "seek"
        match = re.fullmatch(r"/job/([0-9]+)", path)
        if match:
            ids = [match[1]]
        elif re.fullmatch(r"/(?:[^/]+-)?jobs(?:-in-[^/]+)?(?:/in-[^/]+)?", path, re.I):
            ids = query.get("jobId", [])
    elif host == "au.indeed.com" and path in ("/viewjob", "/jobs"):
        site = "indeed"
        ids = query.get("jk" if path == "/viewjob" else "vjk", [])
    else:
        raise ValueError("Use a LinkedIn, SEEK or Indeed Australia job URL.")
    if len(ids) != 1 or not valid_id(site, ids[0]):
        raise ValueError("Select one search result to provide a unique ID.")
    return site, ids[0], SITES[site][1].format(ids[0])
