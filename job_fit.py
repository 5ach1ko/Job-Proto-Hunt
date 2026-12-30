"""Rank confirmed jobs offline. Optional one-job, explicit AI evidence review."""
import json
import os
from pathlib import Path
import re
from xml.etree import ElementTree
from zipfile import ZipFile, BadZipFile

import core
from candidate_fit import WEIGHTS, components, assess, weighted

W="{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
MAX_BYTES=4*1024*1024


def resume_text(path):
    """Read document body, including table paragraphs, without launching Office."""
    path=Path(path)
    try:
        if path.stat().st_size>16*1024*1024:
            raise ValueError("Resume exceeds 16 MB.")
        if path.suffix.lower()==".txt":
            text=path.read_text(encoding="utf-8-sig")
        elif path.suffix.lower()==".docx":
            with ZipFile(path) as doc:
                part=doc.getinfo("word/document.xml")
                if part.file_size>MAX_BYTES: raise ValueError("Resume text too large.")
                raw=doc.read(part)
            if b"<!DOCTYPE" in raw.upper(): raise ValueError("Unsupported document format.")
            root=ElementTree.fromstring(raw)
            lines=[]
            for p in root.iter(W+"p"):
                parts=[]
                for e in p.iter():
                    if e.tag==W+"t": parts.append(e.text or "")
                    elif e.tag in (W+"tab",W+"br",W+"cr"): parts.append(" ")
                line=" ".join("".join(parts).split())
                if line: lines.append(line)
            text="\n".join(lines)
        else:
            raise ValueError("Select a DOCX or UTF-8 TXT resume.")
    except (OSError,UnicodeError,BadZipFile,KeyError,RuntimeError,ElementTree.ParseError):
        raise ValueError("Cannot read text. Check for damage, encryption or file locks.") from None
    if not text.strip() or len(text)>100000:
        raise ValueError("Resume empty or longer than 100,000 characters.")
    return text.strip()


def eligible(job):
    return job["stage"]=="Not applied" and job["jd_label"]=="Confirmed" and bool(job["jd"].strip())


def apply_choices(job,base,choices):
    result={"matched":[],"missing":[],"ignored":[]}
    for source in ("matched","missing"):
        for item in base[source]:
            choice=choices.get(item["name"])
            if choice=="Not required":
                result["ignored"].append(item)
            elif choice=="No resume evidence" and source=="matched":
                result["missing"].append(dict(item,resume="",exact=False))
            else:
                result[source].append(item)
    total=len(result["matched"])+len(result["missing"])
    score=round(100*len(result["matched"])/total) if total else None
    profile=assess(base,result["matched"],result["missing"])
    fit=profile["fit"]
    if job["analysis"]["decision"]!="Keep":
        priority,level="Review screening",4
    elif total<3 or fit is None:
        priority,level="Limited evidence",3
    elif fit>=70:
        priority,level="Review first",0
    elif fit>=40:
        priority,level="Recommended",1
    else:
        priority,level="Review later",2
    return dict(job=job,priority=priority,level=level,total=total,score=score,base=base,**result,**profile)


def rank(jobs,resume):
    if not resume.strip(): raise ValueError("Select a resume containing text.")
    rows=[apply_choices(j,components(j,resume),{}) for j in jobs if eligible(j)]
    return ordered(rows)


def ordered(rows):
    return sorted(rows,key=lambda row:(row["level"],-(row["fit"] or 0),-(row["score"] or 0),-row["total"]))


def report(row):
    job=row["job"]
    a=job["analysis"]
    count=len(row["matched"])
    pct="Not scored" if row["score"] is None else str(row["score"])+"%"
    lines=[job["title"],job["company"]+"  ·  "+job["location"],
           f'{row["priority"]}   ·   Skill coverage {count}/{row["total"]}   ·   {pct}',
           "Screening "+a["decision"]+"   ·   Eligibility "+a["identity"]+" (unscored)"]
    if a.get("experience_minimum") is not None:
        lines.append(f'Minimum experience {a["experience_minimum"]} years')
    lines.extend(r["detail"] for r in a.get("reasons",[]) if not r["passed"])
    fit="—" if row["fit"] is None else str(row["fit"])
    lines.extend(["",f'Overall match {fit}   ·   Effective weight {row["active_weight"]}/100',
                  "Weighted average of recognized categories only. This is not a probability of success."])
    for name,w in WEIGHTS.items():
        g=row["groups"].get(name)
        if not g:
            lines.append(f"{name}({w}) No requirements recognized. Unscored.")
            continue
        lines.append(f'{name}({w}) {g["value"]:.0%}  ·  {g["detail"]}')
        if g["jd"]: lines.append("Job  "+g["jd"])
        if g["resume"]: lines.append("Resume  "+g["resume"])
    soft=[x for x in row["matched"]+row["missing"] if x.get("soft")]
    if soft:
        lines.extend(["",f'Exact soft skill matches {sum(x["exact"] for x in soft)}/{len(soft)} categories',
                      "Related terms count too. Keep claims accurate when editing."])
    for heading,key in [("No clear resume evidence","missing"),("Present in both texts","matched")]:
        lines.extend(["",heading+"  ·  "+str(len(row[key]))])
        for item in row[key]:
            label=item["name"]
            if item.get("soft"):
                status="Exact match" if item["exact"] else "Related wording" if item["resume"] else "Missing evidence"
                label+=f' ×{item["weight"]}  ·  {status}'
            lines.extend(["",label,"Job  "+item["jd"]])
            if item["resume"]: lines.append("Resume  "+item["resume"])
    if row["ignored"]:
        lines.extend(["","Excluded manually ·  "+", ".join(x["name"] for x in row["ignored"])])
    if not row["total"]: lines.append("No skills recognized. Review the description manually.")
    return "\n".join(lines)


def redact(text):
    text=re.sub(r"(?i)https?://\S+|www\.\S+|[\w.+-]+@[\w.-]+\.[a-z]{2,}","[Link or email removed]",text)
    return re.sub(r"(?<!\w)\+?\d(?:[\d ()-]{6,}\d)(?!\w)","[Number removed]",text)


def review_inputs(job,resume):
    # Omit the first nonempty resume line by default. The user can edit the preview.
    lines=resume.strip().splitlines()
    return redact(job["jd"]),redact("\n".join(lines[1:]) if len(lines)>1 else resume)


def analyse(key,jd,resume,local_groups=None):
    if not jd.strip() or not resume.strip() or len(jd)+len(resume)>60000:
        raise core.ApiError("Both fields are required. Limit total text to 60,000 characters.")
    core.check(key)
    instruction="""Compare the job description and resume.
Return JSON {"items":[{"dimension":"Responsibilities","fit":"partial","job_quote":"...","resume_quote":"...","note":"..."}]}.
Identify up to six distinct job requirements. Use only Responsibilities for duties, Projects for project requirements,
Industry for domain requirements. Include each applicable category. Classify fit as direct, partial or missing
(missing iff resume_quote is empty). Omit education, seniority, years, identity, citizenship, visas,
clearance, work rights, names and contact information. Each job_quote is verbatim, contiguous, 8 to 350 characters.
For each, supply a verbatim contiguous 8 to 350 character resume_quote supporting it or an empty string if absent.
Write note in concise English explaining fit, limitations or a question for the applicant. Do not score the applicant."""
    response=core.api(key,"chat/completions",dict(model=os.getenv("DEEPSEEK_MODEL","deepseek-flash"),
        response_format={"type":"json_object"},thinking={"type":"disabled"},max_tokens=4096,
        messages=[dict(role="system",content=instruction),
                  dict(role="user",content=json.dumps(dict(jd=jd,resume=resume),ensure_ascii=False))]))
    try:
        choice=response["choices"][0]
        if choice["finish_reason"]!="stop":
            raise core.ApiError("Incomplete response. Nothing saved. Shorten the text or check the model.")
        items=json.loads(choice["message"]["content"])["items"]
        if not isinstance(items,list) or not 1<=len(items)<=6: raise ValueError
        lines=["AI Duty comparison · For review only. Local ranking unchanged"]
        buckets={k:[] for k in ("Responsibilities","Projects","Industry")}
        seen=set()
        for item in items:
            j,r,n=item["job_quote"],item["resume_quote"],item["note"]
            if not all(isinstance(x,str) for x in (j,r,n)): raise ValueError
            if not 8<=len(j)<=350 or j not in jd or not n.strip() or len(n)>500: raise ValueError
            if r and (not 8<=len(r)<=350 or r not in resume): raise ValueError
            dim,kind=item["dimension"],item["fit"]
            value={"direct":1,"partial":.5,"missing":0}[kind]
            if bool(value)!=bool(r.strip()) or j in seen: raise ValueError
            seen.add(j)
            buckets[dim].append(value)
            lines.extend(["",f"{dim}  {value:.0%}","Job  "+j,"Resume  "+(r or "No direct evidence"),"Analysis  "+n])
        if local_groups is not None:
            groups=dict(local_groups)
            changed=[]
            for dim,values in buckets.items():
                if values:
                    groups[dim]=dict(value=sum(values)/len(values))
                    changed.append(dim)
            score,weight=weighted(groups)
            lines.insert(1,f'AI Revised score {score}  ·  Effective weight {weight}/100\nReview preview {", ".join(changed)}, Other categories keep their local scores.')
        return "\n".join(lines)
    except (KeyError,IndexError,ValueError,TypeError):
        raise core.ApiError("Format or citation check failed. Result discarded.") from None
