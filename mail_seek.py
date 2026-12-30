"""SEEK job alert parser.

Independent SEEK adapter.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

SOURCE = "seek"


def _clean_url(url):
    if url is None:
        return ""
    return re.sub(r"\s+", " ", str(url)).strip().rstrip(".,);]\"'")


def _host_matches(host, domain):
    return host == domain or host.endswith("." + domain)


def extract_job_ref(url):
    """Match SEEK URL and return (source, source_id) or None."""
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
    if not (_host_matches(host, "seek.com.au") or _host_matches(host, "seek.com")):
        return None
    path = parts.path or ""
    match = re.search(r"/job/(\d+)", path)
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
    """Parse one SEEK card."""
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
    """Parse SEEK email bytes or one card."""
    if isinstance(context, dict):
        return parse_entry(context)
    import mail_import

    return mail_import.parse_eml(raw, SOURCE if context is None else context)
