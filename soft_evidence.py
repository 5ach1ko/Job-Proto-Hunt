"""Offline English soft-skill evidence, using literal source offsets."""
import re

# Keep the full surface form of each trigger for literal comparisons.
_RULES = {
    "Communication": (
        r"communications?|communicators?|communicat(?:e[ds]?|ing)(?: (?:clearly|effectively))?",
        r"(?:explain(?:ed|ing|s)?|translat(?:e[ds]?|ing)|convey(?:ed|ing|s)?|shar(?:e[ds]?|ing)) "
        r"(?:(?:complex|technical|key|data|analytical|the|business) ){0,3}"
        r"(?:findings|insights|results|concepts|information|data|ideas|analysis|updates)",
        r"(?:wrote|write|prepared|drafted) (?:clear |executive |weekly )?(?:reports|briefings|summaries)",
        r"(?:present(?:ed|ing|s)?|deliver(?:ed|ing|s)?) (?:key |technical |complex )?"
        r"(?:insights|findings|results|updates|recommendations) to \w+",
        r"(?:briefed|briefing) (?:senior )?(?:leaders|managers|executives|clients|stakeholders)",
        r"(?:wrote|drafted|delivered) (?:weekly |monthly )?(?:updates|reports|briefs)",
        r"active listening|written and (?:verbal|oral) skills",
    ),
    "Stakeholder management": (
        r"stakeholders?[- ](?:management|engagement|relations(?:hips?)?|liaison|coordination|consultation|communication)",
        r"(?:manag(?:e[ds]?|ing)|engag(?:e[ds]?|ing)|liais(?:e[ds]?|ing)|work(?:ed|ing|s)?|"
        r"collaborat(?:e[ds]?|ing)|consult(?:ed|ing|s)?|partner(?:ed|ing|s)?|communicat(?:e[ds]?|ing)|"
        r"coordinat(?:e[ds]?|ing)|meet(?:ing|s)?|met|align(?:ed|ing|s)?|influenc(?:e[ds]?|ing)) "
        r"(?:(?:closely|directly|effectively|with|key|internal|and|external|business|senior|multiple|diverse|project) ){0,8}stakeholders?",
        r"(?:built|build|maintained|developed|managed|fostered) (?:strong )?relationships with (?:key |business )?stakeholders?",
        r"(?:gathered|gather|elicited|collected|clarified) stakeholder requirements",
        r"(?:gathered|gather|elicited|collected|clarified|confirmed) (?:business )?requirements from (?:key |business )?stakeholders?",
    ),
    "Problem solving": (
        r"problem[- ]solv(?:ing|ers?)|troubleshoot(?:ing|s)?|troubleshot|root[- ]cause analysis",
        r"(?:solv(?:e[ds]?|ing)|resolv(?:e[ds]?|ing)|fix(?:ed|ing|es)?|diagnos(?:e[ds]?|ing)|"
        r"investigat(?:e[ds]?|ing)|address(?:ed|ing|es)?) "
        r"(?:(?:complex|technical|business|operational|data|quality|customer|reporting|critical|production|system|recurring|analytical|the) ){0,4}"
        r"(?:issues?|problems?|errors?|discrepancies|discrepancy|challenges?|failures?|bugs?|anomalies|defects?|incidents?)",
        r"(?:identified|identify|found|determined|analysed|analyzed|investigated) (?:the )?root causes?",
    ),
    "Collaboration": (
        r"team[- ]?work|team player|collaborat(?:ion|ive(?:ly)?|e[ds]?|ing)",
        r"cross[- ]functional(?:ly| (?:teams?|collaboration|projects?|partnerships?|coordination))",
        r"(?:work(?:ed|ing|s)?|partner(?:ed|ing|s)?) (?:closely )?with (?:the |a )?(?!cross[- ]functional)[\w-]+ teams?",
        r"(?:work(?:ed|s|ing)?|partner(?:ed|s|ing)?|coordinat(?:e[ds]?|ing)|cooperat(?:e[ds]?|ing)) "
        r"(?:(?:closely|effectively|together|collaboratively) )?"
        r"(?:across (?:multiple |different )?(?:teams|functions|departments)|as (?:part of )?a team|"
        r"(?:with|in) (?:a |other |multiple |different |the |a multidisciplinary )?(?:teams?|colleagues|peers|engineers|designers|analysts|departments|finance|sales|marketing|operations|product))",
    ),
    "Attention to detail": (
        r"attention to details?|detail[- ]orient(?:ed|ated)|eye for detail|meticulous(?:ly)?",
        r"(?:double[- ]check(?:ed|ing)?|proofread(?:ing)?|checked|reviewed|verified|audited|validated) "
        r"(?:all )?(?:reports?|data|records|figures|documents|entries) for (?:accuracy|errors|inconsistencies)",
    ),
    "Adaptability": (
        r"adaptability|adaptable|flexibility|flexible(?! (?:hours|schedule|work|location))",
        r"(?:adapt(?:ed|ing|s)?|adjust(?:ed|ing|s)?|respond(?:ed|ing|s)?) (?:quickly |well )?to "
        r"(?:change|changes|(?:new|changing|shifting|evolving) (?:requirements|priorities|environments?|tools|conditions|needs))",
    ),
    "Time management": (
        r"time[- ]management|manag(?:e[ds]?|ing) (?:my |your |own )?time",
        r"(?:meet(?:s|ing)?|met|manag(?:e[ds]?|ing)) (?:tight |multiple |competing |strict |project )?deadlines?",
        r"(?:prioriti[sz](?:e[ds]?|ing|ation)|multitask(?:ing)?)",
        r"(?:managed|manage|balanced|balance|juggled|juggle) (?:competing|multiple|conflicting) (?:priorities|tasks|projects)",
    ),
    "Presentation": (
        r"presentations?|public speaking|presenters?",
        r"present(?:ed|s|ing)? (?:the |key |technical |complex |monthly |data )?"
        r"(?:findings|insights|reports?|results|analysis|recommendations|proposals?|updates|data|dashboards?|to \w+)",
    ),
    "Leadership": (
        r"leadership|team leader|mentoring|coaching|mentored|coached",
        r"(?:led|lead(?:s|ing)?|supervis(?:e[ds]?|ing)|manag(?:e[ds]?|ing)|mentor(?:ed|s|ing)?|coach(?:ed|es|ing)?) "
        r"(?:(?:a|the|an|small|project|cross[- ]functional|junior|new|\d+) ){0,4}"
        r"(?:teams?|projects?|initiatives?|staff|analysts?|interns?|colleagues|employees|developers|engineers|members|hires)",
    ),
    "Critical thinking": (
        r"critical[- ]thinking|critical thinker|analytical thinking|think(?:s|ing)? critically",
        r"(?:critically (?:evaluat|assess|analys|analyz)\w*|(?:challenged|tested|questioned|evaluated|examined) "
        r"(?:key |underlying )?(?:assumptions|evidence|alternatives))",
    ),
}
_WEIGHTS = {"Communication": 2, "Stakeholder management": 2,
            "Problem solving": 2, "Collaboration": 2}


def _flex_spaces(part):
    """Let literal spaces match runs of spaces/tabs without touching char classes."""
    out = []
    in_class = False
    i = 0
    while i < len(part):
        ch = part[i]
        if ch == "\\" and i + 1 < len(part):
            out.append(part[i:i + 2])
            i += 2
            continue
        if in_class:
            out.append(ch)
            if ch == "]":
                in_class = False
        elif ch == "[":
            in_class = True
            out.append(ch)
        elif ch == " ":
            out.append(r"[ \t]+")
        else:
            out.append(ch)
        i += 1
    return "".join(out)


_PATTERNS = {
    name: re.compile(
        r"\b(?:" + "|".join(_flex_spaces(part) for part in parts) + r")\b", re.I)
    for name, parts in _RULES.items()
}
_CLAUSE = re.compile(r"(?<!\d)\.|\.(?!\d)|[;!?\r\n•]|\b(?:but|however|whereas|yet)\b", re.I)
_NEGATIVE = re.compile(
    r"\b(?:no|not(?! only| just| merely)|never|without|neither|nor|"
    r"lack(?:s|ed|ing)?|unable|cannot|\w+n['’]t|poor|weak|zero|(?<!\.)0 years?)\b", re.I)
_AFTER = re.compile(
    r"\s*(?:(?:skills?|experience|abilities|ability|expertise|training|is|are|was|were|will be|"
    r"would be|prior experience|capabilities|in this role)\s*)*"
    r"[:\-–—]?\s*(?:not\b|never\b|(?:is|are|was|were)n['’]t\b|none\b|zero\b|0\b(?!\.\d)|"
    r"n['’]t\b|unnecessary\b|no longer\b|no\b|"
    r"absent\b|missing\b|non[- ]?existent\b|"
    r"(?:(?:very|extremely|quite|really|rather|somewhat|so|completely|totally|entirely|"
    r"utterly|wholly|absolutely|deeply)\s+)?(?:lacking|poor|weak)\b|"
    r"(?:(?:a|an|the)\s+(?:skill|quality|ability|competency|trait|strength|area)|"
    r"something|anything|one)\s+"
    r"(?:I|we|you)\s+(?:lack|do not have|don['’]t have|have no|have not|"
    r"am not|are not|was not|were not)\b)", re.I)
_LIST = re.compile(r"\s*(?:skills?|experience)?\s*(?:,|/|&|and\b|or\b|nor\b)\s*(?:and |or )?", re.I)


def _hits(text):
    """Index positive phrases in source order, retaining the first example of each."""
    found = {}
    for clause in _CLAUSE.split(text):
        hits = sorted((m.start(), m.end(), name)
                      for name, pattern in _PATTERNS.items()
                      for m in pattern.finditer(clause))
        # A trailing 'not required' can govern a whole coordinated list.
        denied = set()
        next_start = None
        for start, end, name in reversed(hits):
            if (_AFTER.match(clause, end) or
                    (next_start is not None and
                     (end >= next_start or _LIST.fullmatch(clause, end, next_start)))):
                denied.add(start)
                next_start = start
            else:
                next_start = None
        for start, end, name in hits:
            if start in denied or end - start > 240:
                continue
            left = clause[max(0, start - 160):start]
            # Reset at a fresh positive assertion, not at "or" in a list.
            left = re.split(r",\s*(?=(?:strong|excellent|proven|effective|demonstrated|I|we)\b)"
                            r"|\b(?:and|,)\s+(?=(?:I|we|you|have|has|had|possess|possesses|"
                            r"strong|excellent|proven|effective|demonstrated)\b)"
                            r"|\b(?:required|needed|necessary|essential|mandatory|obligatory|"
                            r"compulsory|expected)\b\s*"
                            r"(?:,\s*(?:and|or)?\s*|\s+(?:and|or)\s+)", left, flags=re.I)[-1]
            if _NEGATIVE.search(left):
                continue
            phrase = clause[start:end].casefold()
            offset = max(0, min(start - (240 - (end - start)) // 2, len(clause) - 240))
            found.setdefault(name, {}).setdefault(phrase, clause[offset:offset + 240].strip())
    return found


def soft_matches(jd: str, resume: str) -> list[dict]:
    """Prefer a shared literal phrase, preserving first JD category order."""
    required, supplied = _hits(jd), _hits(resume)
    rows = []
    for name, phrases in required.items():
        evidence = supplied.get(name, {})
        jd_phrase = resume_phrase = None
        for phrase in phrases:
            if phrase in evidence:
                jd_phrase, resume_phrase = phrase, phrase
                break
            for candidate in evidence:
                if re.search(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", candidate):
                    jd_phrase, resume_phrase = phrase, candidate
                    break
            if jd_phrase is not None:
                break
        exact = jd_phrase is not None
        if not exact:
            jd_phrase = next(iter(phrases))
        rows.append(dict(
            name=name, jd=phrases[jd_phrase],
            resume=(evidence[resume_phrase] if exact else
                    evidence.get(jd_phrase, next(iter(evidence.values()), ""))),
            weight=_WEIGHTS.get(name, 1), exact=exact))
    return rows
