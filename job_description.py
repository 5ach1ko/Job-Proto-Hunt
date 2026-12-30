"""Extract job descriptions as plain text. No browser cookies or scripts."""
import html
import json
import re
import unicodedata
import urllib.request
import urllib.error
from urllib.parse import urlsplit
from html.parser import HTMLParser
from dataclasses import dataclass
from mail_import import _extract_job_ref

LIMIT = 6 * 1024 * 1024
START = {"about the job", "about this job", "job description", "About the job", "Job summary", "Job description"}
END = {"about the company","more jobs","similar jobs","jobs you may be interested in",
       "benefits found in job post","Benefits","… less","... less",
       "set alert for similar jobs","set alert for similar jobs on","set alert for this job",
       "set alert for similar jobs off","see how you compare to other applicants",
       "see how you compare to others who clicked apply","meet the hiring team",
       "job search faster with premium","show less","see less","seniority level",
       "About the company","Similar jobs","Show less"}
BLOCKS = set("div p br li tr ul ol h1 h2 h3 h4 h5 section article main hr header footer".split())


@dataclass(frozen=True)
class Candidate:
    body: str
    origin: str
    title: str = ""
    company: str = ""
    canonical: str = ""


def clean(text):
    return "\n".join(s for line in text.splitlines() if (s:=" ".join(line.split())))


def normalize(text):
    return re.sub(r"[\W_]+"," ",unicodedata.normalize("NFKC",text).casefold().replace("&"," and ")).strip()


class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts=[]
        self.scripts=[]
        self.skip=None
        self.json_script=False
        self.canonical=""
        self.micro=[]
        self.frames=[]
        self.brand=""
        self.scopes=0

    def handle_starttag(self,tag,attrs):
        if self.skip: return
        a=dict(attrs)
        if (a.get("itemtype") or "").endswith("/JobPosting"):
            self.scopes+=1
        if tag=="img" and a.get("itemprop")=="logo":
            self.brand=a.get("alt") or ""
        if tag not in {"area","base","br","col","embed","hr","img","input","link","meta","param","source","track","wbr"}:
            self.frames.append((tag,a.get("itemprop"),len(self.parts)))
        if tag in {"style","script","noscript","svg","template","title"}:
            self.skip=tag
            self.json_script=tag=="script" and (a.get("type") or "").lower().split(";")[0]=="application/ld+json"
        elif tag=="link" and a.get("rel")=="canonical":
            self.canonical=a.get("href") or ""
        elif tag in BLOCKS:
            self.parts.append("\n")

    def handle_endtag(self,tag):
        if self.frames and self.frames[-1][0]==tag:
            _,prop,start=self.frames.pop()
            if prop in ("description","title"):
                self.micro.append((prop,clean("".join(self.parts[start:]))))
        if self.skip==tag:
            self.skip=None
            self.json_script=False
        elif tag in BLOCKS and not self.skip:
            self.parts.append("\n")

    def handle_data(self,data):
        if self.json_script: self.scripts.append(data)
        if not self.skip: self.parts.append(data)

    def text(self):
        return clean("".join(self.parts))


def structured(page):
    for raw in page.scripts:
        try: data=json.loads(raw)
        except (ValueError,RecursionError): continue
        stack=[data]
        while stack:
            obj=stack.pop()
            if isinstance(obj,list):
                stack.extend(obj)
            elif isinstance(obj,dict):
                stack.extend(obj.values())
                types=obj.get("@type",[])
                if isinstance(types,str): types=[types]
                if not isinstance(types,list) or not any(str(t).split("/")[-1]=="JobPosting" for t in types):
                    continue
                desc=obj.get("description")
                if not isinstance(desc,str) or not desc.strip(): continue
                org=obj.get("hiringOrganization")
                if isinstance(org,dict): org=org.get("name")
                body=Page()
                if "&lt;" in desc and "<" not in desc: desc=html.unescape(desc)
                body.feed(desc)
                body.close()
                yield Candidate(body.text(),"JobPosting",str(obj.get("title") or ""),str(org or ""),page.canonical)


def check_body(text):
    if not text.strip(): raise ValueError("No description found.")
    if len(text)>150000: raise ValueError("Select only this job description.")
    if re.search(r"(?im)(?:…|\.{3})[ \t]*more[ \t]*$|^more[ \t]*$",text):
        raise ValueError("Expand … more and copy again.")
    if re.search(r"(?im)(?:^|\s|…|\.\.\.)(?:see more|show more|展开|显示更多|查看更多)\s*$|(?:…|\.\.\.)\s*\Z", text):
        raise ValueError("Description may be truncated. Expand See more and copy again.")
    lines=[line for line in text.splitlines() if line.strip()]
    for i,line in enumerate(lines):
        for match in re.finditer(r"(?i)(?<![\w])read[ \t]+more[ \t]*$",line):
            before=line[:match.start()]
            if (not re.search(r"\w",before)
                    or re.search(r"(?:…|\.{3})\s*$",before)
                    or i==len(lines)-1):
                raise ValueError("Description may be truncated. Expand See more and copy again.")
    if re.search(r"(?im)^(?:join linkedin to view|sign in to view|please verify you are human|security verification)",text):
        raise ValueError("Full description not visible. Open the original post.")
    return text


def from_text(text, origin="Copied page", canonical=""):
    lines=clean(text).splitlines()
    headings=[i for i,x in enumerate(lines) if x.rstrip("：: ").casefold() in START]
    if not headings: raise ValueError("Include the About the job heading or paste plain text in Edit.")
    start=headings[0]
    out=[]
    for line in lines[start+1:]:
        key=line.rstrip("：: ").casefold()
        if key in END: break
        if key in START and key==lines[start].rstrip("：: ").casefold() and out:
            raise ValueError("Copy one job only.")
        out.append(line)
    return Candidate(check_body("\n".join(out)),origin,canonical=canonical)


def from_html(text):
    page=Page()
    page.feed(text)
    page.close()
    candidates=list(dict.fromkeys(structured(page)))
    if len(candidates)>1: raise ValueError("Open a single posting.")
    if candidates:
        check_body(candidates[0].body)
        return candidates[0]
    if page.scopes==1:
        micro=dict(page.micro)
        if micro.get("description"):
            return Candidate(check_body(micro["description"]),"JobPosting · Microdata",
                             html.unescape(micro.get("title","").partition("\n")[0]),page.brand,page.canonical)
    return from_text(page.text(),"HTML · About the job",page.canonical)


def validate(candidate,job):
    check_body(candidate.body)
    if candidate.canonical:
        ref=_extract_job_ref(candidate.canonical)
        if ref and ref not in [(s["source"],s["source_id"]) for s in job["sources"]]:
            raise ValueError("Job ID mismatch. Not saved.")
    if candidate.title and job["title"] and normalize(candidate.title)!=normalize(job["title"]):
        raise ValueError("Job title mismatch: "+candidate.title[:160])
    a,b=normalize(candidate.company),normalize(job["company"])
    if a and b and a!=b and not (a.startswith(b+" ") or b.startswith(a+" ")):
        raise ValueError("Employer mismatch: "+candidate.company[:120])
    return "Verify company, title, location and description ending."


def public_url(value):
    """Only support known public job endpoints. No arbitrary redirects."""
    if not value or any(ch.isspace() or ch=="\\" or ord(ch)<32 for ch in value):
        return ""
    try: u=urlsplit(value)
    except ValueError: return ""
    if u.scheme!="https": return ""
    host=u.netloc.lower()
    if host=="www.bmwgroup.jobs" and re.fullmatch(r"/[a-z-]+/jobfinder/job-description(?:-copy)?\.\d+\.html",u.path):
        return "https://"+host+u.path
    match=re.fullmatch(r"/([A-Za-z0-9_-]+)/jobs/(\d+)/?",u.path)
    if host in ("boards.greenhouse.io","job-boards.greenhouse.io") and match:
        return "https://boards-api.greenhouse.io/v1/boards/"+match[1]+"/jobs/"+match[2]
    if host=="jobs.lever.co" and re.fullmatch(r"/[\w-]+/[A-Fa-f0-9-]{32,36}/?",u.path):
        return "https://"+host+u.path
    return ""


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args): return None


def fetch(url):
    address=public_url(url)
    if not address: raise ValueError("Import a saved page or copy text for this URL.")
    try:
        with urllib.request.build_opener(NoRedirect).open(address,timeout=16) as response:
            data=response.read(LIMIT+1)
    except urllib.error.HTTPError as exc:
        exc.close()
        raise ValueError(f"Job page returned HTTP {exc.code}, Check that the posting is active.") from None
    except OSError:
        raise ValueError("Offline or timed out. Existing record retained.") from None
    if len(data)>LIMIT: raise ValueError("Page too large. Copy the description.")
    text=data.decode("utf-8-sig","replace")
    if urlsplit(address).hostname=="boards-api.greenhouse.io":
        obj=json.loads(text)
        if not isinstance(obj,dict) or str(obj.get("id"))!=address.split("/")[-1]:
            raise ValueError("No matching job in the API response.")
        page=Page()
        page.feed(html.unescape(obj.get("content") or ""))
        page.close()
        return Candidate(check_body(page.text()),"Greenhouse",obj.get("title") or "",obj.get("company_name") or "")
    return from_html(text)
