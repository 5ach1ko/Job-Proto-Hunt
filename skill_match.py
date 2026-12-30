"""Offline, rule-based comparison of skill mentions in two plain texts."""

import re


_ALIASES = {
    "Python": r"python(?:[23](?:\.\d+)*)?",
    "SQL": r"(?:(?:ms|microsoft) )?(?:sql(?: server)?|structured query language|t-sql|pl/sql)",
    "R": r"r(?!\s*(?:&|and\b)\s*d\b)",
    "Power BI": r"(?:(?:ms|microsoft) )?(?:powerbi|power bi)(?: desktop)?",
    "Tableau": r"tableau",
    "Excel": r"(?:ms|microsoft) excel|excel(?!\s+(?:in|at|as|by)\b)",
    "Power Query": r"powerquery|power query",
    "DAX": r"dax|data analysis expressions",
    "ETL": r"etl|extract,? transform,? (?:and )?load",
    "AWS": r"aws|amazon web services",
    "Azure": r"(?:(?:ms|microsoft) )?azure",
    "machine learning": r"machine learning|ml",
    "pandas": r"pandas",
    "statistics": r"statistics|stats|statistical (?:analysis|modelling|modeling|methods)",
    "data visualisation": r"data visuali[sz]ations?|data viz",
    "stakeholder management": r"stakeholder management|managing stakeholders|manage stakeholders",
    "communication": r"communications?|communicat(?:e|ing) effectively",
}
_NAMES = list(_ALIASES)
_SKILL = re.compile(
    r"(?<!\w)(?:" + "|".join(
        f"(?P<s{i}>" + pattern.replace(" ", r"[ \t-]+") + ")"
        for i, pattern in enumerate(_ALIASES.values())
    ) + r")(?!\w)", re.I
)
_SENTENCE = re.compile(r".+?(?:[.!?]+(?=\s|$)|[;\r\n。！？；•]|$)")
_BREAK = re.compile(r"\b(?:but|however|whereas|although|yet|while|except)\b|[，]", re.I)
_JOIN = re.compile(
    r"(?:\s|[,/&+()]|\b(?:and|or|nor|plus|with|in|on|at|of|for|to|using|use|ms|"
    r"the|a|an|as|well|also|microsoft|oracle|amazon|google|ibm|sap|adobe|"
    r"redshift|databricks|salesforce|server|desktop)\b)*", re.I
)
_BEFORE = re.compile(
    r"\b(?:no|without|zero|(?<![.,])0+(?:[.,]0+)?(?![.,]\d|\d|\s*[-–+]\s*\d)|neither|lack(?:s|ing)?(?: of)?|not(?! only\b)|"
    r"never|cannot|can['’]t|unfamiliar|inexperienced|unable|don['’]t|doesn['’]t|"
    r"didn['’]t|haven['’]t|hasn['’]t|isn['’]t|aren['’]t)"
    r"(?:\s+(?:any|a|an|prior|previous|professional|practical|direct|hands-on|"
    r"commercial|relevant|formal|working|real|advanced|basic|existing|"
    r"experience|exposure|background|skills?|knowledge|expertise|proficiency|"
    r"familiarity|familiar|proficient|experienced|training|need|needed|requirement|"
    r"required|require|requires|mandatory|essential|necessary|expected|must|"
    r"have|had|used?|using|work(?:ed)?|know|in|with|of|for|to|on|at|"
    r"whatsoever|all|years?|months?|weeks?|line|lines|server|desktop|"
    r"microsoft|oracle|amazon|google|ibm|sap|adobe|redshift|databricks|salesforce|"
    r"candidates?|applicants?|you|us|them|him|her|me|people|staff|employees?|"
    r"individuals?|anyone|someone|somebody|"
    r"programming|programmed|cod(?:e|ed|ing)|"
    r"written|wrote|built|building|develop(?:ed|ing)?|learn(?:ed|ing)?|"
    r"stud(?:y|ied|ying)|trained|taught|got|gotten|looking|seeking|able))*"
    r"[\s:(-]*$", re.I
)
_AFTER = re.compile(
    r"^[\s,:(-]*(?:(?:programming|language|skills?|knowledge|expertise|"
    r"proficiency|experience|training|background|exposure|is|are|will|be|"
    r"would|was|were|strictly|absolutely|prior|previous)[\s:]+)*"
    r"(?:(?:not|isn['’]t|aren['’]t|won['’]t|never|no longer)\s+"
    r"(?:(?:strictly|a|an|be|needed to be)\s+)*(?:required|needed|necessary|"
    r"mandatory|essential|expected|used|prerequisite|requirement|must|preferred)"
    r"|unnecessary|none|zero|0+(?:[.,]0+)?(?![.,]\d|\d|\s*[-–+]\s*\d)|no experience(?!\s+(?:in|with|of)\b))\b", re.I
)


def _groups(clause):
    """Keep coordinated lists together so a shared negation covers every item."""
    group = []
    for hit in _SKILL.finditer(clause):
        if group and not _JOIN.fullmatch(clause[group[-1].end():hit.start()]):
            yield group
            group = []
        group.append(hit)
    if group:
        yield group


def _positive_hits(clause):
    groups = list(_groups(clause))
    for i, group in enumerate(groups):
        left = groups[i - 1][-1].end() if i else 0
        right = groups[i + 1][0].start() if i + 1 < len(groups) else len(clause)
        before = clause[left:group[0].start()]
        after = clause[group[-1].end():right]
        if not _BEFORE.search(before) and not _AFTER.match(after):
            yield from group


def _evidence(text):
    found = {}
    for sentence in _SENTENCE.finditer(text):
        original = sentence.group()
        start = 0
        for boundary in _BREAK.finditer(original):
            end = boundary.start()
            _collect(found, original, start, end)
            start = boundary.end()
        _collect(found, original, start, len(original))
    return found


def _collect(found, sentence, start, end):
    for hit in _positive_hits(sentence[start:end]):
        name = _NAMES[hit.lastindex - 1]
        if name in found:
            continue
        center = start + (hit.start() + hit.end()) // 2
        offset = max(0, min(center - 120, len(sentence) - 240))
        found[name] = sentence[offset:offset + 240].strip()


def match_skills(jd, resume):
    """Return coverage of distinct positive JD skills with verbatim evidence."""
    required = _evidence(jd)
    supplied = _evidence(resume) if required else {}
    matched, missing = [], []
    for name, quote in required.items():
        evidence = supplied.get(name, "")
        target = matched if evidence else missing
        target.append(dict(name=name, jd=quote, resume=evidence))
    score = round(100 * len(matched) / len(required)) if required and resume.strip() else None
    return dict(score=score, matched=matched, missing=missing)
