"""Job screening and evidence using core.locate.

Filters: field, location and explicit minimum of four or more years.
Senior titles and preferred experience are advisory. Eligibility does not affect ranking.
"""

from __future__ import annotations

import bisect
import re

import core

AI_RE = re.compile(
    r"\bai\b|artificial intelligence|machine learning|deep learning|\bml\b|\bnlp\b|\bllm\b",
    re.I,
)
ANALYST_RE = re.compile(r"analyst|analytics", re.I)
DATA_RE = re.compile(r"\bdata\b", re.I)
DIRECTION_RULES = (("AI", AI_RE), ("Analyst", ANALYST_RE), ("Data", DATA_RE))

WORD_NUMBERS = {
    "zero": 0,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "thirteen": 13,
    "fourteen": 14,
    "fifteen": 15,
    "sixteen": 16,
    "seventeen": 17,
    "eighteen": 18,
    "nineteen": 19,
    "twenty": 20,
    "thirty": 30,
}
_WORD_NUMBER_PATTERN = (
    r"twenty(?:[-\s](?:one|two|three|four|five|six|seven|eight|nine))?"
    r"|thirty|nineteen|eighteen|seventeen|sixteen|fifteen|fourteen|thirteen"
    r"|twelve|eleven|ten|nine|eight|seven|six|five|four|three|two|one|zero"
)
_NUMBER_PATTERN = r"(?:\d{1,2}|" + _WORD_NUMBER_PATTERN + r")"

YEARS_RE = re.compile(
    r"(?<![\w.])(" + _NUMBER_PATTERN + r")\s*(?:\+|plus)?\s*"
    r"(?:(?:[-–—]|to)\s*(" + _NUMBER_PATTERN + r")\s*)?"
    r"(?:-\s*)?(?:years?|yrs?)\b",
    re.I,
)
ENTRY_RE = re.compile(
    r"\b(?:entry[-\s]?level|graduate|grad program|junior|intern(?:ship)?s?)\b|"
    r"no experience (?:required|necessary)|"
    r"\b0\s*[-–]\s*1\s*years?\b",
    re.I,
)
SENIOR_RE = re.compile(
    r"\b(?:senior|sr\.?|lead|principal|staff|manager|head of|director)\b",
    re.I,
)
PREFERRED_RE = re.compile(
    r"\bpreferred\b|\bdesirable\b|\badvantage(?:ous)?\b|nice to have|"
    r"\bideally\b|a plus|is a plus|\boptional\b|"
    r"\bnot\s+(?:required|necessary|needed|mandatory|essential)\b|"
    r"\b(?:is|are|was|were)\s+(?:not|never)\s+"
    r"(?:required|necessary|needed|mandatory|essential)\b|"
    r"\b(?:isn't|aren't|wasn't|weren't)\s+"
    r"(?:required|necessary|needed|mandatory|essential)\b",
    re.I,
)
MAX_ONLY_RE = re.compile(
    r"\bup to\b|\bless than\b|\bno more than\b|\bmaximum of\b|\bat most\b",
    re.I,
)
HISTORY_RE = re.compile(
    r"\bfounded\b|\bestablished\b|in business|company history|"
    r"years? of operation|operating for|"
    r"\bwe(?:\s+have|['’]ve)\s+(?:(?:over|more\s+than|at\s+least|nearly|almost)\s+)?"
    + _NUMBER_PATTERN
    + r"\+?\s*(?:-\s*)?years?\b|"
    r"\b(?:our|the)\s+(?:company|organisation|organization|business|firm|team)\s+"
    r"(?:has|have|brings?|offers?)\s+"
    r"(?:(?:over|more\s+than|at\s+least|nearly|almost)\s+)?"
    + _NUMBER_PATTERN
    + r"\+?\s*(?:-\s*)?years?\b|"
    r"\b(?:company|organisation|organization|business|firm)\s+"
    r"(?:has|have|brings?|offers?)\s+"
    r"(?:(?:over|more\s+than|at\s+least|nearly|almost)\s+)?"
    + _NUMBER_PATTERN
    + r"\+?\s*(?:-\s*)?years?\b",
    re.I,
)
LEAVE_BENEFIT_RE = re.compile(
    r"\blong\s+service\s+leave\b|\bservice\s+leave\b|"
    r"\b(?:annual|personal|sick|carer'?s?|parental|maternity|paternity|"
    r"study|recharge|volunteer|wellbeing|paid|unpaid)\s+leave\b|"
    r"\bleave\s+(?:entitlement|loading|balance|accrual|provision)s?\b|"
    r"\b(?:sabbatical|redundancy|severance)\b",
    re.I,
)
BENEFIT_RE = re.compile(
    r"\bbenefits?\b|\bperks?\b|\bsuperannuation\b|\bsalary\b|\bwages?\b|"
    r"\bbonus(?:es)?\b|\ballowances?\b|\bentitlements?\b|\bincentives?\b|"
    r"\bpackages?\b|\brewards?\b|\brecognition\b",
    re.I,
)
EXPERIENCE_CONTEXT_RE = re.compile(
    r"\bexperience(?:d)?\b|\bbackground\b|\btrack record\b|\bwork(?:ing|ed)?\b|"
    r"\b(?:industry|relevant|professional|hands-on|practical|role|position|career)\b",
    re.I,
)
AFTER_RE = re.compile(
    r"\b(?:after|upon|once|following|post|completion of)\b",
    re.I,
)
_PR_NOT_PUBLIC_RELATIONS = (
    r"(?!\s+(?:agency|firm|company|consultancy|consulting|team|"
    r"professional|career|industry)\b)"
)
CLEARANCE_PATTERNS = (
    re.compile(r"security clearance", re.I),
    re.compile(r"baseline clearance", re.I),
    re.compile(r"\bnv\s*[12]\b", re.I),
    re.compile(r"negative vetting", re.I),
    re.compile(r"\bagsva\b", re.I),
)
CITIZEN_PATTERNS = CLEARANCE_PATTERNS + (
    re.compile(
        r"\bcitizenship\b[\s(:-]*(?:is|are|becomes?)?[\s(]*(?:a\s+)?"
        r"(?:mandatory|required|essential|necessary|compulsory|requirement)\b",
        re.I,
    ),
    re.compile(
        r"\b(?:must|should|need to|needs to|required to|are required to|"
        r"is required to)\s+(?:be|hold|have|possess)\s+"
        r"(?:(?:a|an|the|valid|current|full)\s+)*"
        r"australian\s+citizen(?:s|ship)?\b",
        re.I,
    ),
    re.compile(r"\bonly\s+(?:australian\s+)?citizens?\b", re.I),
    re.compile(r"\baustralian\s+citizens?\s+only\b", re.I),
    re.compile(r"\bcitizens?\s+only\b", re.I),
)
PR_PATTERNS = (
    re.compile(r"\bpermanent\s+residen(?:t|ts|cy|cies)\b", re.I),
    re.compile(
        r"\bpr\b" + _PR_NOT_PUBLIC_RELATIONS
        + r"[^.\n]{0,40}\b(?:citizens?|citizenship|visa|resident|work|"
        r"rights|sponsors?|holders?)\b",
        re.I,
    ),
    re.compile(
        r"\b(?:citizens?|visa|resident|work|rights|holders?)\b"
        r"[^.\n]{0,40}\bpr\b" + _PR_NOT_PUBLIC_RELATIONS,
        re.I,
    ),
    re.compile(
        r"\bcitizenship\b[^.\n]{0,25}?\b(?:or|/)\b[^.\n]{0,25}?\bpr\b"
        + _PR_NOT_PUBLIC_RELATIONS,
        re.I,
    ),
    re.compile(r"\bpr\s*(?:/|or|and)\s*(?:citizens?|permanent)", re.I),
    re.compile(r"\baustralian\s+pr\b" + _PR_NOT_PUBLIC_RELATIONS, re.I),
)
OPEN_WELCOME_RE = re.compile(
    r"\bwelcomes?\s+(?:applications?|expressions?\s+of\s+interest)\s+from\b",
    re.I,
)

NEGATION_BEFORE_RE = re.compile(
    r"\b(?:no|not|without|never|neither|nor)\b|\b\w+n['’]t\b",
    re.I,
)
NEGATION_AFTER_RE = re.compile(
    r"\b(?:is|are|was|were|will be|would be)\s+(?:not|never)\s+"
    r"(?:a\s+)?(?:required|necessary|needed|mandatory|essential|requirement|"
    r"accepted|allowed|considered|sufficient|valid)\b"
    r"|\b(?:isn't|aren't|wasn't|weren't)\s+"
    r"(?:a\s+)?(?:required|necessary|needed|mandatory|essential|requirement|"
    r"accepted|allowed|considered|sufficient|valid)\b"
    r"|\b(?:not|never)\s+(?:a\s+)?(?:required|necessary|needed|mandatory|"
    r"essential|requirement|accepted|allowed|considered|sufficient|valid)\b",
    re.I,
)
CLAUSE_BREAK_RE = re.compile(
    r"[,;:]|\b(?:and|but|however|while|although|yet|whereas|plus)\b",
    re.I,
)
_SEGMENT_BOUNDARY_RE = re.compile(
    r"[,;.!?\n]|\b(?:and|or|but|however|while|although)\b",
    re.I,
)
_ALTERNATIVE_BETWEEN_RE = re.compile(
    r"\bor\b(?:\s+(?:at\s+least|minimum(?:\s+of)?|over|more\s+than))?\s*$",
    re.I,
)


def _clean(value):
    if value is None:
        return ""
    return re.sub(r"\s+", " ", str(value)).strip()


def _clean_preserving_newlines(value):
    if value is None:
        return ""
    text = str(value).replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[^\S\n]+", " ", text)
    return text.strip()


def _reason(rule, kind, passed, detail):
    return {"rule": rule, "type": kind, "passed": bool(passed), "detail": detail}


def _clause(text, start, end, positions=None):
    if positions is None:
        positions = [index for index, char in enumerate(text) if char in ",;.\n"]
    left_index = bisect.bisect_left(positions, start) - 1
    left = positions[left_index] if left_index >= 0 else -1
    right_index = bisect.bisect_left(positions, end)
    right = positions[right_index] if right_index < len(positions) else len(text)
    return text[left + 1:right].strip()


def _segment_boundaries(text):
    starts = []
    ends = []
    for boundary in _SEGMENT_BOUNDARY_RE.finditer(text):
        starts.append(boundary.start())
        ends.append(boundary.end())
    return starts, ends


def _segment_bounds(text, start, end, boundaries=None):
    if boundaries is None:
        boundaries = _segment_boundaries(text)
    starts, ends = boundaries
    left_index = bisect.bisect_right(ends, start) - 1
    left = ends[left_index] if left_index >= 0 else 0
    right_index = bisect.bisect_left(starts, end)
    right = starts[right_index] if right_index < len(starts) else len(text)
    return left, right


def _sentence_bounds(text, start, end, positions=None):
    if positions is None:
        positions = [index for index, char in enumerate(text) if char in ".!?\n"]
    left_index = bisect.bisect_left(positions, start) - 1
    left = positions[left_index] + 1 if left_index >= 0 else 0
    right_index = bisect.bisect_left(positions, end)
    right = positions[right_index] if right_index < len(positions) else len(text)
    return left, right


def _detect_directions(title, jd):
    found = []
    title_text = _clean(title)
    jd_text = _clean(jd)
    for name, pattern in DIRECTION_RULES:
        if pattern.search(title_text):
            found.append({"name": name, "where": "title"})
        elif pattern.search(jd_text):
            found.append({"name": name, "where": "jd"})
    return found


def _number_value(token):
    token = token.lower().strip()
    if token.isdigit():
        return int(token)
    total = 0
    for part in re.split(r"[-\s]+", token):
        value = WORD_NUMBERS.get(part)
        if value is None:
            return None
        total += value
    return total


def _has_non_experience_context(text, match, left, right, sentence_positions):
    segment = text[left:right]
    if not EXPERIENCE_CONTEXT_RE.search(segment):
        if LEAVE_BENEFIT_RE.search(segment) or BENEFIT_RE.search(segment):
            return True
    prefix = text[left:match.start()]
    if AFTER_RE.search(prefix):
        _, sentence_right = _sentence_bounds(
            text, match.start(), match.end(), sentence_positions
        )
        suffix = text[match.end():sentence_right]
        if LEAVE_BENEFIT_RE.search(suffix) or BENEFIT_RE.search(suffix):
            return True
    return False


def _parse_experience(text):
    text = _clean_preserving_newlines(text)
    preferred = []
    hard_candidates = []
    segment_boundaries = _segment_boundaries(text)
    clause_positions = [
        index for index, char in enumerate(text) if char in ",;.\n"
    ]
    sentence_positions = [
        index for index, char in enumerate(text) if char in ".!?\n"
    ]
    for match in YEARS_RE.finditer(text):
        number = _number_value(match.group(1))
        if number is None or number > 25:
            continue
        clause = _clause(text, match.start(), match.end(), clause_positions)
        if not clause:
            clause = match.group(0)
        if HISTORY_RE.search(clause):
            continue
        if MAX_ONLY_RE.search(clause):
            continue
        left, right = _segment_bounds(
            text, match.start(), match.end(), segment_boundaries
        )
        if _has_non_experience_context(
            text, match, left, right, sentence_positions
        ):
            continue
        segment = text[left:right]
        if PREFERRED_RE.search(segment):
            preferred.append({"years": number, "evidence": clause})
            continue
        hard_candidates.append(
            {
                "years": number,
                "evidence": clause,
                "start": match.start(),
                "end": match.end(),
            }
        )
    groups = []
    for item in hard_candidates:
        if groups:
            previous = groups[-1][-1]
            between = text[previous["end"]:item["start"]]
            if (
                _ALTERNATIVE_BETWEEN_RE.search(between)
                and not re.search(r"[.!?\n]", between)
            ):
                groups[-1].append(item)
                continue
        groups.append([item])
    hard = [
        {"years": item["years"], "evidence": item["evidence"]}
        for group in groups
        for item in group
    ]
    minimum = max(
        (min(item["years"] for item in group) for group in groups),
        default=None,
    )
    return {"minimum": minimum, "hard": hard, "preferred": preferred}


def _entry_level(title, text):
    return bool(ENTRY_RE.search(_clean(title) + "\n" + _clean(text)))


def _is_negated(sentence, match):
    start, end = match.start(), match.end()
    if NEGATION_BEFORE_RE.search(match.group(0)):
        return True
    left = 0
    for boundary in CLAUSE_BREAK_RE.finditer(sentence, 0, start):
        left = boundary.end()
    right_match = CLAUSE_BREAK_RE.search(sentence, end)
    right = right_match.start() if right_match else len(sentence)
    before = sentence[left:start]
    after = sentence[end:right]
    if NEGATION_BEFORE_RE.search(before):
        return True
    if NEGATION_AFTER_RE.search(after):
        return True
    return False


def _has_requirement(patterns, sentence):
    for pattern in patterns:
        for match in pattern.finditer(sentence):
            if not _is_negated(sentence, match):
                return True
    return False


def _identity(jd):
    text = "" if jd is None else str(jd)
    sentences = re.split(r"(?<=[.!?])\s+|\n+", text)
    citizen_evidence = []
    pr_evidence = []
    for sentence in sentences:
        sentence = _clean(sentence)
        if not sentence:
            continue
        clearance = _has_requirement(CLEARANCE_PATTERNS, sentence)
        citizen = _has_requirement(CITIZEN_PATTERNS, sentence)
        pr = _has_requirement(PR_PATTERNS, sentence)
        if (
            pr
            and OPEN_WELCOME_RE.search(sentence)
            and not citizen
            and not clearance
        ):
            pr = False
        if citizen and pr:
            if clearance:
                citizen_evidence.append(sentence[:240])
            else:
                pr_evidence.append(sentence[:240])
        elif citizen:
            citizen_evidence.append(sentence[:240])
        elif pr:
            pr_evidence.append(sentence[:240])
    if citizen_evidence:
        return "CITIZEN", citizen_evidence[:3]
    if pr_evidence:
        return "PR", pr_evidence[:3]
    return "None", []


def screen(job):
    """Return decision, reasons, field, experience, eligibility and location evidence."""
    if not isinstance(job, dict):
        raise TypeError("job must be a dictionary")
    title = _clean(job.get("title"))
    jd = "" if job.get("jd") is None else str(job.get("jd"))
    pending = not jd.strip() or job.get("jd_label","Confirmed")!="Confirmed"
    if pending:
        jd = ""
    location_text = _clean(job.get("location"))
    company_address = _clean(job.get("company_address"))
    reasons = []
    needs_review = False

    directions = _detect_directions(title, jd)
    if directions:
        names = " / ".join(item["name"] for item in directions)
        only_jd = all(item["where"] == "jd" for item in directions)
        detail = "Field: " + names
        if only_jd:
            detail += " (in description only)"
        reasons.append(_reason("direction", "hard", True, detail))
    elif pending and "jd_label" in job:
        reasons.append(_reason("direction","info",True,"Title needs review About the job"))
    else:
        reasons.append(
            _reason("direction", "hard", False, "No AI, Analyst or Data match")
        )

    loc_decision, loc_detail = core.locate(location_text, company_address)
    reasons.append(
        _reason(
            "location",
            "hard",
            loc_decision == "Keep",
            "Location: " + loc_decision + " · " + loc_detail,
        )
    )

    experience = _parse_experience(title + "\n" + jd)
    minimum = experience["minimum"]
    entry = _entry_level(title, jd)
    hard_evidence = "; ".join(item["evidence"] for item in experience["hard"])
    if minimum is not None and minimum >= 4 and entry:
        needs_review = True
        reasons.append(
            _reason(
                "experience",
                "hard",
                True,
                "Experience conflict: entry-level or graduate role requires at least "
                + str(minimum)
                + " years (source: "
                + hard_evidence
                + "), Keep for review",
            )
        )
    elif minimum is not None and minimum >= 4:
        reasons.append(
            _reason(
                "experience",
                "hard",
                False,
                "Explicit minimum: " + str(minimum) + " years, above 0–3 year range (source: "
                + hard_evidence
                + ")",
            )
        )
    elif minimum is not None:
        reasons.append(
            _reason(
                "experience",
                "hard",
                True,
                "Minimum experience " + str(minimum) + " years, within 0–3 year range",
            )
        )
    elif entry:
        reasons.append(
            _reason(
                "experience",
                "hard",
                True,
                "Entry Level / Graduate job without a four-year minimum",
            )
        )
    else:
        reasons.append(
            _reason(
                "experience",
                "hard",
                True,
                "No explicit experience minimum",
            )
        )

    for item in experience["preferred"]:
        reasons.append(
            _reason(
                "experience",
                "preference",
                True,
                "Preferred experience: " + item["evidence"] + ", advisory only",
            )
        )

    if SENIOR_RE.search(title):
        reasons.append(
            _reason(
                "seniority",
                "preference",
                True,
                "Senior or management title. Advisory only",
            )
        )

    identity, identity_evidence = _identity(jd)
    rights = [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", jd)
              if re.search(r"\bright[s]? to work (?:in|within) Australia\b|\b(?:work|working) rights\b", s, re.I)]
    if pending:
        identity="Check"
        if minimum is None:
            reasons=[r for r in reasons if r["rule"]!="experience"]
            reasons.append(_reason("experience","info",True,"Verify experience. Add About the job"))
        reasons.append(_reason("identity","info",True,"Check work rights. No confirmed JD"))
    elif identity_evidence:
        reasons.append(
            _reason(
                "identity",
                "info",
                True,
                "Eligibility: " + identity + " · Source: " + identity_evidence[0] + "",
            )
        )
    else:
        reasons.append(
            _reason(
                "identity",
                "info",
                True,
                "Eligibility: no explicit citizenship, PR or clearance requirement",
            )
        )

    for evidence in rights[:3]:
        reasons.append(_reason("work_rights","info",True,"Work rights: "+evidence+""))
    hard_fail = any(
        reason["type"] == "hard" and not reason["passed"] for reason in reasons
    )
    return {
        "job_id": _clean(job.get("job_id")),
        "decision": "Skip" if hard_fail else ("Check" if pending and not directions else "Keep"),
        "needs_review": needs_review,
        "reasons": reasons,
        "directions": [item["name"] for item in directions],
        "experience_minimum": minimum,
        "identity": identity,
        "identity_evidence": identity_evidence,
        "work_rights_evidence": rights,
        "jd_pending": pending,
        "location": {"decision": loc_decision, "detail": loc_detail},
    }


def screen_all(jobs):
    return [screen(job) for job in jobs]
