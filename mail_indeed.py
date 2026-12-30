"""Indeed job alert parser.

Independent Indeed adapter.
"""

from __future__ import annotations

import re
from urllib.parse import parse_qsl, urlsplit

SOURCE = "indeed"


def _clean_url(url):
    if url is None:
        return ""
    return re.sub(r"\s+", " ", str(url)).strip().rstrip(".,);]\"'")


def _host_matches(host, domain):
    return host == domain or host.endswith("." + domain)


def extract_job_ref(url):
    """Match Indeed URL and return (source, source_id) or None."""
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
    if not (_host_matches(host, "indeed.com") or _host_matches(host, "indeed.com.au")):
        return None
    path = parts.path or ""
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    job_key = query.get("jk")
    if job_key:
        return (SOURCE, job_key)
    match = re.search(r"/viewjob/([A-Za-z0-9]+)", path)
    if match:
        return (SOURCE, match.group(1))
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
    return {"linked": False, "skip": False, "pre_tokens": pre_tokens}


def parse_card(context):
    """Parse one Indeed card."""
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
    """Parse Indeed email bytes or one card."""
    if isinstance(context, dict):
        return parse_entry(context)
    import mail_import

    return mail_import.parse_eml(raw, SOURCE if context is None else context)
