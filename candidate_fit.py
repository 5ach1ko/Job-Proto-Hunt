"""Evidence-based candidate ranking, separate from plain skill coverage."""
import re
from soft_evidence import soft_matches
from skill_match import match_skills

WEIGHTS={"Responsibilities":25,"Technical":25,"Soft skills":20,"Education":10,"Projects":10,"Experience & level":5,"Industry":5}
FIELDS={
    "Data Science":r"data science",
    "Computer Science":r"computer science",
    "Computing":r"computing(?: and software systems)?",
    "Information Technology":r"information technology|(?-i:IT)",
    "Mathematics":r"(?:(?:applied|pure|discrete) )?(?:mathematics|maths?)",
    "Statistics":r"statistics",
    "Software Engineering":r"software engineering",
    "Engineering":r"engineering",
    "Analytics":r"(?:business |data )?analytics",
    "Economics":r"economics",
    "Commerce":r"commerce",
    "Finance":r"finance",
    "Business":r"business",
    "Science":r"science|[bm]\.?sc\.?|b\.s\.",
    "Design":r"design",
    "Physics":r"physics",
    "Biology":r"biology",
    "STEM":r"stem",
}
FIELD_RE=re.compile(r"\b(?:"+"|".join(f"(?P<f{i}>{pattern})" for i,pattern in enumerate(FIELDS.values()))+r")(?!\w)",re.I)
LEVEL=re.compile(r"\b(bachelor(?:['’]s|s)?|b\.?sc|b\.s|b\.a|master(?:['’]s|s)?(?!\s+data)|m\.?sc|ph\.?d|doctorate|undergraduate|postgraduate)\b",re.I)
EDU=re.compile(r"\b(?:degrees?|majors?|majored|majoring|qualifications? in|graduate in|tertiary|academic background|discipline|field of study|studies in)\b",re.I)
RELATED=re.compile(r"\b(?:related|similar|relevant|equivalent|associated)\b",re.I)
QUANT={"Data Science","Statistics","Mathematics","Analytics"}
TECH={"Data Science","Computing","Computer Science","Software Engineering","Information Technology"}
STEM=QUANT|TECH|{"Engineering","Science","Physics","Biology"}

def fields(text):
    return list(dict.fromkeys(list(FIELDS)[m.lastindex-1] for m in FIELD_RE.finditer(text)))

def level(text):
    m=LEVEL.search(text)
    if not m: return 0
    return 3 if m[0].lower().startswith(("ph","doc")) else 2 if m[0].lower().startswith(("m","post")) else 1

def education_lines(text):
    lines=[s.strip() for s in re.split(r"\n+|(?<!\b[A-Z]\.[A-Z]\.)(?<=[.!?])\s+(?=[A-Z])",text) if s.strip()]
    for i,line in enumerate(lines):
        if not (LEVEL.search(line) or EDU.search(line) or re.match(r"^(?:education|academic qualifications?)\b",line,re.I)
                or re.match(r"^qualifications?\s*:",line,re.I) and len(fields(line))>=2
                or re.search(r"\b(?:graduates?|background)\s+(?:in|of)\b",line,re.I) and fields(line)): continue
        if re.search(r"\b(?:no (?:\w+ ){0,2}degree|degree (?:is )?not required|did not complete|not a graduate)\b",line,re.I): continue
        for extra in lines[i+1:i+3]:
            if re.match(r"^(?:major(?:s|ing)?\b|speciali[sz]ation\b|field of study\b)",extra,re.I):
                line+="\n"+extra
            elif set(fields(line))<={"Science"} and fields(extra) and not FIELD_RE.sub("",extra).strip(" /,•()|-"):
                line+="\n"+extra
            else: break
        if level(line) or fields(line) or re.search(r"\bdegrees?\b",line,re.I):
            yield line

def education(jd,cv):
    requirements=list(education_lines(jd))
    if not requirements: return None
    req=max(requirements,key=lambda x:(bool(fields(x)),bool(level(x))))
    wanted=fields(req)
    # "Bachelor of Science in Computing" must not accept every BSc.
    if len(wanted)>1 and re.search(r"\b(?:bachelor|master) of science\b|\b[bm]\.?sc\b|\bb\.s\.",req,re.I):
        wanted=[w for w in wanted if w!="Science"]
    if len(wanted)>1 and re.search(r"\bbachelor of design\b",req,re.I):
        wanted=[w for w in wanted if w!="Design"]
    minimum=level(req)
    best=dict(value=0,detail="No clear degree or major evidence",jd=req,resume="")
    if not wanted and re.search(r"\b(?:in|of)\s+\w+",req,re.I) and not RELATED.search(req):
        return dict(best,detail="Major not recognized. Review manually")
    for line in education_lines(cv):
        if not level(line) and not re.search(r"\b(?:degrees?|major(?:s|ed|ing)?|education|graduat(?:e|ed)|qualification)\b",line,re.I):
            continue
        got=fields(line)
        found=set(got)
        if re.search(r"\b(?:bachelor|master) of science\b|\bb\.?sc\b",line,re.I):
            found.add("Science")
        matching=found.intersection(wanted)
        if not wanted or matching or ("STEM" in wanted and found & STEM):
            value=1
            note="Degree keyword matched"
        elif any(set(wanted)&g and found&g for g in (QUANT,TECH)):
            value=.5 if RELATED.search(req) else 0
            note="Related field. Confirm acceptance with employer"
        else:
            value=0
            note="No direct evidence for listed major"
        if minimum and level(line)<minimum:
            value=0
            note="Degree level unverified"
        if best["resume"] and value<=best["value"]: continue
        best=dict(value=value,detail=note,jd=req,resume=line)
    best["detail"]+="  ·  "+(" / ".join(wanted) or "Degree required")
    return best

DUTIES={
    "Reporting and dashboards":r"dashboards?|reporting|reports?",
    "Data analysis":r"data analysis|analy[sz](?:e|ing|ed) (?:the )?data",
    "Data cleaning":r"data clean(?:ing|sing)|clean(?:ed|ing)? (?:the )?data",
    "Data quality":r"data quality|data validation|validate data",
    "Data pipelines":r"data pipelines?|data integration",
    "Business requirements":r"business requirements|requirements gathering|gather(?:ed|ing)? requirements",
    "Forecasting":r"forecast(?:ing|ed|s)?|predictive model(?:ling|ing|s)?",
    "Process improvement":r"process improvement|process automation|automat(?:e|ing|ed) (?:a |the )?process",
    "Experiment design":r"a/b test(?:ing|s)?|experimental design",
    "Machine learning":r"(?:build|train|deploy|develop)(?:ed|ing)? (?:machine learning |ml )?models?",
}
INDUSTRY={"Finance":r"banking|financial services","Healthcare":r"healthcare|health care|hospital[s]?",
          "Retail":r"retail|e-commerce","Insurance":r"insurance","Energy":r"energy sector|renewable energy",
          "Telecommunications":r"telecommunications|telco","Logistics":r"logistics|supply chain"}
PROJECT={"Project delivery":r"project delivery|delivered (?:a |the )?project|project management|end.to.end project",
         "Project experience":r"project experience|experience (?:delivering|working on) projects?"}

def positive(rx,text):
    for match in rx.finditer(text):
        left=text[max(0,match.start()-90):match.start()]
        right=text[match.end():match.end()+90]
        if re.search(r"\b(?:no|without|lack(?:ing)?|never|not)(?:\s+(?:any|prior|relevant|experience|in|with|the|a|of|building|developing))*\s*$",left,re.I):
            continue
        if re.match(r"^(?:\s+(?:industry|experience|background|skills?|is|are))*\s+(?:not (?:required|necessary|needed)|unnecessary)\b",right,re.I):
            continue
        return match

def concepts(jd,cv,terms):
    evidence=[]
    for name,pattern in terms.items():
        rx=re.compile(r"\b(?:"+pattern+r")\b",re.I)
        m=positive(rx,jd)
        if not m: continue
        r=positive(rx,cv)
        evidence.append(dict(name=name,jd=m[0],resume=r[0] if r else "",weight=1))
    return evidence


def components(job,cv):
    jd=job["jd"]
    original=match_skills(jd,cv)
    soft=soft_matches(jd,cv)
    for k in ("matched","missing"):
        original[k]=[x for x in original[k] if x["name"].lower() not in ("communication","stakeholder management")]
    for item in soft:
        original["matched" if item["resume"] else "missing"].append(dict(item,soft=True))
    groups={"Education":education(jd,cv)}
    for category,terms in (("Responsibilities",DUTIES),("Industry",INDUSTRY),("Projects",PROJECT)):
        groups[category]=coverage(concepts(jd,cv,terms))
    required=job["analysis"].get("experience_minimum")
    if required and required>0:
        claim=positive(re.compile(r"(?<![\d.\-–])\b(\d{1,2}(?:\.\d+)?)\+?\s+years?['’]?\s+(?:of\s+)?(?:relevant |professional |work )*experience\b",re.I),cv)
        groups["Experience & level"]=dict(value=min(1,float(claim[1])/required) if claim else 0,
            detail=f"Job minimum: {required} years, "+("Resume states "+claim[1]+" years" if claim else "Total experience not stated. Review manually"),
            jd="",resume=claim[0] if claim else "")
    elif re.search(r"\b(?:junior|entry[- ]level|graduate)\b",job.get("title",""),re.I):
        entry=re.search(r"\b(?:junior|entry[- ]level|recent graduate|graduate (?:analyst|engineer|developer)|fresh graduate)\b",cv,re.I)
        if entry:
            groups["Experience & level"]=dict(value=1,detail="Entry-level role matches resume signals",jd=job["title"],resume=entry[0])
    original.pop("score")
    original["groups"]=groups
    return original


def coverage(items):
    if not items: return None
    value=sum(x.get("weight",1) for x in items if x["resume"])/sum(x.get("weight",1) for x in items)
    return dict(value=value,detail=", ".join(x["name"]+(" ✓" if x["resume"] else " ?") for x in items),jd="",resume="")


def weighted(groups):
    active={k:v for k,v in groups.items() if v is not None}
    weight=sum(WEIGHTS[k] for k in active)
    score=round(sum(WEIGHTS[k]*v["value"] for k,v in active.items())*100/weight) if weight else None
    return score,weight


def assess(base,matched,missing):
    groups=dict(base.get("groups",{}))
    items=matched+missing
    for name,soft in (("Technical",False),("Soft skills",True)):
        groups[name]=coverage([x for x in items if bool(x.get("soft"))==soft])
    score,weight=weighted(groups)
    return dict(fit=score,active_weight=weight,groups=groups)
