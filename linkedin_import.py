"""Local, one-shot import of a user-selected LinkedIn job or saved page."""
import ctypes
from ctypes import wintypes
from dataclasses import replace
from email import policy
from email.parser import BytesParser
import re
from urllib.parse import urlsplit, parse_qs

from job_description import Candidate, LIMIT, START, check_body, clean, from_html, from_text, validate


def linkedin_id(url):
    try:
        u=urlsplit(url)
        if u.scheme!="https" or not re.fullmatch(r"(?:[a-z0-9-]+\.)*linkedin\.com",u.hostname or ""):
            return ""
        match=re.fullmatch(r"/(?:comm/)?jobs/view/(?:[^/]+-)?([0-9]+)/?",u.path)
        if not u.path.startswith(("/jobs/","/comm/jobs/")): return ""
        ids=set([match[1]] if match else [])
        params=parse_qs(u.query)
        for key in ("currentJobId","jobId"):
            ids.update(params.get(key,[]))
        if len(ids)==1 and re.fullmatch(r"[0-9]+",next(iter(ids))):
            return ids.pop()
    except ValueError:
        pass
    return ""


def permalink(job_id):
    if not re.fullmatch("[0-9]+",job_id):
        raise ValueError("Unrecognized LinkedIn ID.")
    return "https://www.linkedin.com/jobs/view/"+job_id+"/"


def clip_source(raw):
    # CF_HTML contains a SourceURL header. Do not retain tracking parameters.
    m=re.search(rb"(?im)^SourceURL:([^\r\n]+)",raw[:8192].split(b"<",1)[0])
    return linkedin_id(m[1].strip().decode("utf8","replace")) if m else ""


def extension_id(raw):
    marker=re.search(rb">JPH-LINKEDIN-V1 ([0-9]{1,32})(?:\s|<)",raw[:8192])
    return marker[1].decode("ascii") if marker else ""


def unpack_copy(text,expected):
    if not text.startswith("JPH-LINKEDIN-V1"): return text
    header,_,body=text.partition("\n")
    if not expected or header.strip()!="JPH-LINKEDIN-V1 "+expected:
        raise ValueError("Extension copied a different job ID. Return to this job.")
    if not body.startswith("About the job") or len(body.strip())<130:
        raise ValueError("Incomplete extension text. Extract again.")
    if any(line.casefold().rstrip(":: ") in START-{"job description"} for line in clean(body).splitlines()[1:]):
        raise ValueError("Duplicate headings. Reload the updated extension and copy only the expanded text.")
    return body


def sequence():
    fn=ctypes.windll.user32.GetClipboardSequenceNumber
    fn.restype=wintypes.DWORD
    return fn()


def read_new_copy(previous):
    """Take one consistent snapshot. Read text only if a job URL is present."""
    user=ctypes.windll.user32
    kernel=ctypes.windll.kernel32
    if sequence()==previous: return None
    if not user.OpenClipboard(None): return None
    try:
        if sequence()==previous: return None
        user.GetClipboardData.argtypes=[wintypes.UINT]
        user.GetClipboardData.restype=wintypes.HANDLE
        kernel.GlobalLock.argtypes=[wintypes.HANDLE]
        kernel.GlobalLock.restype=ctypes.c_void_p
        kernel.GlobalUnlock.argtypes=[wintypes.HANDLE]
        kernel.GlobalSize.argtypes=[wintypes.HANDLE]
        kernel.GlobalSize.restype=ctypes.c_size_t
        def read(fmt,cap):
            handle=user.GetClipboardData(fmt)
            if not handle: return b""
            size=kernel.GlobalSize(handle)
            if fmt==13 and size>cap: raise ValueError("Copy only the description.")
            ptr=kernel.GlobalLock(handle)
            if not ptr: return b""
            try: return ctypes.string_at(ptr,min(size,cap))
            finally: kernel.GlobalUnlock(handle)
        user.RegisterClipboardFormatW.argtypes=[wintypes.LPCWSTR]
        user.RegisterClipboardFormatW.restype=wintypes.UINT
        fmt=user.RegisterClipboardFormatW("HTML Format")
        html=read(fmt,8192) if fmt else b""
        marker=extension_id(html)
        job_id=clip_source(html) or marker
        if not job_id:
            raise ValueError("No verifiable LinkedIn ID. Copy the About the job section and click Read clipboard.")
        text=read(13,LIMIT).decode("utf-16-le","replace").partition("\0")[0]
        if marker and (marker!=job_id or not text.startswith("JPH-LINKEDIN-V1 ")):
            raise ValueError("Clipboard format mismatch. Copy again.")
        return job_id,unpack_copy(text,job_id)
    finally:
        user.CloseClipboard()


def selected_body(text,source_id,expected):
    if source_id!=expected:
        raise ValueError("Wrong job ID. Stopped listening.")
    lines=clean(text).splitlines()
    if any(x.casefold().rstrip(":: ") in START for x in lines):
        body=from_text(text).body
    else:
        if (len(lines)<2 or len(text.strip())<120
                or re.search(r"(?im)^(?:apply now|first name|last name|upload (?:resume|cv)|submit application|sign in|join now)\b",text)):
            raise ValueError("Copy the full description including About the job.")
        body=check_body(clean(text))
    return Candidate(body,"LinkedIn · Verified ID "+source_id,canonical=permalink(source_id))


def saved_page(raw,job,archive=False):
    if len(raw)>LIMIT: raise ValueError("File exceeds 6 MB. Copy the text instead.")
    origin=""
    if archive:
        msg=BytesParser(policy=policy.default).parsebytes(raw)
        part=msg.get_body(preferencelist=("html",))
        if not part: raise ValueError("No HTML body in archive.")
        origin=msg.get("Snapshot-Content-Location","") or part.get("Content-Location","")
        text=part.get_content()
    else:
        text=raw.decode("utf-8-sig")
        marker=re.search(r"<!--\s*saved from url=\(\d+\)(https?://[^\s]+?)\s*-->",text[:8192],re.I)
        if marker: origin=marker[1]
    candidate=from_html(text)
    validate(candidate,job)
    source_id=linkedin_id(origin)
    if source_id:
        candidate=replace(candidate,canonical=permalink(source_id),origin="LinkedIn Archive · "+source_id)
        validate(candidate,job)
    return candidate
