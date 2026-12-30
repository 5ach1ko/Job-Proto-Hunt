"""Offline JD/resume responsibility-phrase overlap audit.

Pure standard-library function ``audit(jd, resume)``:

* Split the JD into responsibility/requirement sections using common headings.
* Stop a section at benefits, company-introduction or application headings.
* Tokenize English text into lowercase ASCII alphanumeric runs.
* For each section, deduplicate its contiguous 8-token phrases and return the
  fraction of those phrases that also occur contiguously in the resume.

Headings are recognized when they occupy their own line (optional markdown
prefix, bullet, trailing colon). Inline "Heading: sentence" lines are treated
as ordinary content to avoid misreading bullet labels such as
"Experience: 5 years" as new sections.
"""
import re

_PHRASE_LEN = 8
_TOKEN_RE = re.compile(r"[a-z0-9]+")
_MAX_HEADING_LEN = 80

_START_PATTERNS = (
    # Responsibilities / duties
    re.compile(
        r"(?:(?:key|main|your|the|primary|core|major|general|day to day|daily|"
        r"position|job|role)\s+)*"
        r"(?:responsibilities|responsibility|duties|duty|accountabilities)"
        r"(?:\s*(?:and|&|/)\s*(?:duties|responsibilities|accountabilities))?"
    ),
    re.compile(
        r"(?:the\s+)?role(?:\s+(?:overview|summary|description|responsibilities|"
        r"duties))?"
    ),
    re.compile(r"about\s+(?:the|this)\s+(?:role|position|job)"),
    re.compile(
        r"what\s+you(?:'ll|\s+will)?\s+(?:be\s+)?"
        r"(?:doing|do|responsible\s+for|working\s+on)"
    ),
    re.compile(
        r"what\s+the\s+role\s+(?:involves|entails|will\s+involve|will\s+do)"
    ),
    re.compile(r"day\s+to\s+day(?:\s+responsibilities)?"),
    # Requirements / skills / candidate profile
    re.compile(
        r"(?:(?:key|minimum|basic|essential|job|position|role|candidate|your|"
        r"desired|preferred|required|selection|skills|technical|soft)\s+)*"
        r"(?:requirements?|qualifications?|skills?|experience)"
        r"(?:\s*(?:and|&|/)\s*(?:experience|skills|qualifications|requirements))?"
    ),
    re.compile(r"(?:(?:key|selection|essential|minimum)\s+)*criteria"),
    re.compile(r"about\s+(?:you|yourself)"),
    re.compile(
        r"what\s+you(?:'ll|\s+will)?\s+"
        r"(?:bring|have|need|require|offer)"
        r"(?:\s+to\s+(?:the|this)\s+role|\s+to\s+us|"
        r"\s+to\s+(?:succeed|be\s+successful))?"
    ),
    re.compile(
        r"what\s+(?:we(?:'re|\s+are)?|are\s+we)\s+"
        r"(?:looking\s+for|seeking|need|require|want)"
    ),
    re.compile(r"what\s+we\s+expect"),
    re.compile(
        r"who\s+(?:you\s+are|we(?:'re|\s+are)?\s+looking\s+for|"
        r"you(?:'ll|\s+will)\s+be)"
    ),
    re.compile(r"you(?:'ll|\s+will)\s+(?:have|need|bring|require|possess)"),
    re.compile(r"you\s+(?:have|possess|bring)"),
    re.compile(
        r"to\s+be\s+(?:successful|considered|eligible)"
        r"(?:\s+in\s+(?:this|the)\s+role)?"
    ),
    re.compile(
        r"(?:candidate\s+|your\s+)?(?:profile|background)"
    ),
    re.compile(
        r"(?:the\s+)?(?:successful|ideal|right)\s+candidate"
        r"(?:\s+(?:will\s+)?(?:have|bring|possess))?"
    ),
    re.compile(
        r"(?:highly\s+)?(?:essential|desirable)"
        r"(?:\s+(?:skills|criteria|requirements))?"
    ),
    re.compile(
        r"your\s+(?:skills|experience|background|profile)"
    ),
    re.compile(r"what\s+you\s+need"),
)

_STOP_PATTERNS = (
    # Benefits, perks, compensation, culture
    re.compile(
        r"(?:(?:employee|company|our|the|key|great|additional|other|extended|"
        r"special)\s+)*"
        r"(?:benefits?|perks?|rewards?|incentives?|compensation|salary|"
        r"remuneration|package|pay)"
        r"(?:\s*(?:and|&|/)\s*(?:benefits?|perks?|rewards?|incentives?|"
        r"compensation|salary|remuneration|package|pay))?"
    ),
    re.compile(
        r"what\s+(?:we(?:\s+can)?|the\s+company|you(?:'ll|\s+will))\s+"
        r"(?:offer|get|receive|provide)"
        r"(?:\s+(?:you|us|our\s+(?:employees|staff|team)))?"
    ),
    re.compile(
        r"what(?:'s|\s+is)\s+(?:in\s+it\s+for\s+(?:you|me|us)|on\s+offer)"
    ),
    re.compile(r"the\s+offer"),
    re.compile(
        r"why\s+(?:join(?:\s+(?:us|the\s+(?:team|company)|"
        r"our\s+(?:team|company)))?|"
        r"work\s+(?:with|for)\s+(?:us|the\s+(?:team|company)|"
        r"our\s+(?:team|company))|"
        r"choose\s+(?:us|the\s+(?:team|company)|our\s+(?:team|company))|"
        r"us|you(?:'ll|\s+will)\s+love(?:\s+(?:working\s+)?"
        r"(?:here|it|with\s+us))?)"
    ),
    re.compile(
        r"our\s+(?:benefits|perks|offers?|culture|values|company|team|story|"
        r"mission|vision|people)"
    ),
    re.compile(r"life\s+at\s+.+"),
    # Company introduction / general information
    re.compile(
        r"about\s+(?:us|(?:our|the)\s+(?:company|business|organisation|"
        r"organization|team|firm|mission|vision|values|culture|history|story))"
    ),
    re.compile(r"who\s+we\s+are"),
    re.compile(
        r"(?:our|the)\s+(?:company|business|organisation|organization)"
        r"(?:\s+(?:overview|profile|background|information))?"
    ),
    re.compile(
        r"company(?:\s+(?:overview|profile|background|description|"
        r"information|culture|values|mission|vision))?"
    ),
    re.compile(r"(?:our\s+)?(?:story|mission|vision|values|culture)"),
    re.compile(r"meet\s+the\s+team"),
    re.compile(
        r"equal\s+(?:employment\s+)?opportunit(?:y|ies)"
        r"(?:\s+employer)?"
    ),
    re.compile(r"eeo(?:\s+(?:statement|policy|employer|information))?"),
    re.compile(r"diversity\s+(?:and|&)\s+inclusion"),
    # Application / administrative
    re.compile(
        r"(?:how\s+to|to)\s+apply(?:\s+(?:now|today|here|online|"
        r"for\s+(?:this|the)\s+(?:job|role|position)))?"
    ),
    re.compile(
        r"apply(?:\s+(?:now|today|here|online|"
        r"for\s+(?:this|the)\s+(?:job|role|position)|via\s+.+))?"
    ),
    re.compile(
        r"applications?\s+(?:process|instructions?|deadline|close|closing|"
        r"open|opening)"
    ),
    re.compile(r"applications?"),
    re.compile(r"(?:next|following)\s+steps"),
    re.compile(
        r"submit\s+(?:your\s+)?application"
        r"(?:\s+(?:now|today|online|here))?"
    ),
    re.compile(r"how\s+(?:do|can)\s+i\s+apply(?:\s+(?:now|online))?"),
    re.compile(
        r"interested(?:\s+in\s+(?:this|the)\s+"
        r"(?:role|position|opportunity|job))?"
    ),
    re.compile(
        r"contact(?:\s+(?:us|details|information|our\s+(?:team|recruiter)))?"
        r"(?:\s+(?:here|today|for\s+more\s+information))?"
    ),
    re.compile(
        r"further\s+(?:information|enquiries|enquires)"
        r"(?:\s+(?:available|here))?"
    ),
    re.compile(
        r"(?:any\s+)?questions(?:\s+(?:about|regarding)\s+"
        r"(?:this|the)\s+(?:role|job|position|opportunity))?"
    ),
    re.compile(r"get\s+in\s+touch(?:\s+(?:with\s+us|today|here))?"),
    re.compile(
        r"privacy(?:\s+(?:policy|statement|notice|information|"
        r"collection\s+(?:notice|statement)|cookies?|"
        r"(?:and|&)\s+(?:cookies?|data\s+protection)))?"
    ),
    re.compile(
        r"disclaimer(?:\s+(?:notice|statement|information))?"
    ),
    re.compile(
        r"(?:(?:recruitment|employment|staffing)\s+)?agenc(?:y|ies)"
        r"(?:\s+(?:only|notice|disclaimer|applications?|contact|details))?"
    ),
    re.compile(
        r"no\s+(?:(?:recruitment|employment|staffing)\s+)?"
        r"agenc(?:y|ies)(?:\s+(?:please|thanks|thank\s+you|"
        r"applications?|contact))?"
    ),
    re.compile(r"additional\s+information"),
)


def _tokenize(text):
    """Lowercase ASCII alphanumeric runs as tokens."""
    if not text:
        return []
    return _TOKEN_RE.findall(text.lower())


def _unique_ngrams(tokens, size=_PHRASE_LEN):
    """Return distinct contiguous token tuples of ``size`` in order."""
    if len(tokens) < size:
        return []
    seen = set()
    phrases = []
    for start in range(len(tokens) - size + 1):
        phrase = tuple(tokens[start:start + size])
        if phrase not in seen:
            seen.add(phrase)
            phrases.append(phrase)
    return phrases


def _clean_title(raw_line):
    """Strip harmless markdown/bullet decoration and a trailing colon."""
    text = raw_line.strip()
    text = re.sub(r"^#{1,6}\s*", "", text)
    text = re.sub(r"^[-*\u2022]+\s+", "", text).strip()
    text = re.sub(r"^(\*\*|__)(.+)\1$", r"\2", text).strip()
    text = text.rstrip(": ").strip()
    text = re.sub(r"^(\*\*|__)(.+)\1$", r"\2", text).strip()
    return text


def _heading_key(title):
    key = title.strip().lower()
    key = key.replace("\u2019", "'").replace("\u2018", "'")
    key = re.sub(r"\s+", " ", key).strip()
    return key.rstrip("?.! ")


def _is_work_at_heading(title):
    """Match company headings like "Work at Acme" but not body sentences.

    A heading's organisation name is capitalised (or all caps), whereas an
    imperative body line such as "Work at multiple sites" is sentence case.
    """
    match = re.fullmatch(r"work\s+at\s+(.+)", title, re.IGNORECASE)
    if not match:
        return False
    words = match.group(1).split()
    if not words or len(words) > 4:
        return False
    for word in words:
        token = word.strip(".,!?")
        if not token:
            return False
        if token.lower() in {"our", "the", "us"}:
            continue
        if not token[0].isupper():
            return False
    return True


def _classify_line(raw_line):
    """Return (kind, title) for a standalone heading line, else None."""
    title = _clean_title(raw_line)
    if not title or len(title) > _MAX_HEADING_LEN:
        return None
    key = _heading_key(title)
    if not key:
        return None
    for pattern in _START_PATTERNS:
        if pattern.fullmatch(key):
            return ("start", title)
    for pattern in _STOP_PATTERNS:
        if pattern.fullmatch(key):
            return ("stop", title)
    if _is_work_at_heading(title):
        return ("stop", title)
    return None


def _extract_sections(jd):
    """Extract ordered {title: [segment_token_lists]} from a JD text."""
    segments = {}
    order = []
    current_segment = None

    for raw_line in jd.splitlines():
        if not raw_line.strip():
            continue
        classified = _classify_line(raw_line)
        if classified is not None:
            kind, title = classified
            if kind == "start":
                if title not in segments:
                    segments[title] = []
                    order.append(title)
                current_segment = []
                segments[title].append(current_segment)
            else:
                current_segment = None
            continue
        if current_segment is not None:
            current_segment.extend(_tokenize(raw_line))

    return order, segments


def audit(jd, resume):
    """Return {original heading: fraction of distinct 8-word phrases in resume}.

    Sections with fewer than 8 tokens or no recognizable headings are skipped.
    Returns an empty dict when no section can be audited.
    """
    if not isinstance(jd, str):
        jd = ""
    if not isinstance(resume, str):
        resume = ""

    order, segments = _extract_sections(jd)
    if not order:
        return {}

    resume_tokens = _tokenize(resume)
    resume_phrases = set(_unique_ngrams(resume_tokens, _PHRASE_LEN))

    result = {}
    for title in order:
        phrases = []
        seen = set()
        for segment in segments[title]:
            for phrase in _unique_ngrams(segment, _PHRASE_LEN):
                if phrase not in seen:
                    seen.add(phrase)
                    phrases.append(phrase)
        if not phrases:
            continue
        matched = sum(1 for phrase in phrases if phrase in resume_phrases)
        result[title] = matched / len(phrases)
    return result
