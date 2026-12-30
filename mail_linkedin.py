"""LinkedIn job alert parser.

Independent LinkedIn adapter with HTML card boundaries.
Callers supply shared builders to prevent circular imports.
"""

from __future__ import annotations

import re
from urllib.parse import parse_qsl, urlsplit

SOURCE = "linkedin"


def _clean_url(url):
    if url is None:
        return ""
    return re.sub(r"\s+", " ", str(url)).strip().rstrip(".,);]\"'")


def _host_matches(host, domain):
    return host == domain or host.endswith("." + domain)


def extract_job_ref(url):
    """Match LinkedIn URL and return (source, source_id) or None."""
    raw = _clean_url(url)
    if not raw:
        return None
    candidate = raw if "://" in raw else "https://" + raw
    try:
        parts = urlsplit(candidate)
    except ValueError:
        return None
    host = (parts.hostname or "").casefold()
    if host.startswith("www."):
        host = host[4:]
    if not _host_matches(host, "linkedin.com"):
        return None
    path = parts.path or ""
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    match = re.search(r"/jobs/view/(?:[^/?#]+-)?(\d+)", path)
    if match:
        return (SOURCE, match.group(1))
    job_id = query.get("currentJobId") or query.get("jobId")
    if job_id and re.fullmatch(r"\d+", job_id):
        return (SOURCE, job_id)
    return None


recognize_url = extract_job_ref


def prepare_html_card(
    anchor,
    ref,
    previous_ref,
    following_ref,
    pre_tokens,
    is_label=None,
    is_noise=None,
    is_recommendation=None,
):
    """Apply LinkedIn HTML card boundaries."""
    text = (anchor or "").strip()
    is_label = is_label or (lambda value: False)
    is_noise = is_noise or (lambda value: False)
    is_recommendation = is_recommendation or (lambda value: False)
    linked = bool(text) and not (
        is_label(text) or is_noise(text) or is_recommendation(text)
    )
    # The logo starts the next card. Text before it belongs to the previous
    # employer, even when it contains a richer location.
    if previous_ref is not None and previous_ref != ref:
        pre_tokens = []
    skip = not text and following_ref == ref
    return {"linked": linked, "skip": skip, "pre_tokens": pre_tokens}


def parse_card(context):
    """Parse one LinkedIn card."""
    build_record = context["build_record"]
    return build_record(
        context["url"],
        SOURCE,
        context["source_id"],
        context["title"],
        context["header"],
        context["details"],
        context["apply_links"],
        context["declared"],
        context["result"],
    )


def parse_record(context):
    if context.get("kind") == "html":
        return parse_html(context)
    return parse_plain(context)


def parse_job(context):
    return parse_record(context)


def parse_entry(context):
    return parse_job(context)


def parse_plain(context):
    return parse_card(context)


def parse_html(context):
    return parse_card(context)


def parse_eml(raw=None, context=None):
    """Parse LinkedIn email bytes or one card."""
    if isinstance(context, dict):
        return parse_entry(context)
    import mail_import

    return mail_import.parse_eml(raw, SOURCE if context is None else context)
