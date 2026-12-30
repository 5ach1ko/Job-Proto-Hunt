"""Explicit read-only Gmail imports. No mail changes or background access."""
import base64
import ctypes
from ctypes import wintypes
import hashlib
import http.server
import json
import os
from pathlib import Path
import re
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser

SCOPE="https://www.googleapis.com/auth/gmail.readonly"
AUTH="https://accounts.google.com/o/oauth2/v2/auth"
TOKEN="https://oauth2.googleapis.com/token"
API="https://gmail.googleapis.com/gmail/v1/users/me/"
DEFAULT_LABEL="Job Hunter/LinkedIn"
CACHE=Path(__file__).resolve().parent/"data"/"gmail.dpapi"


class SyncError(Exception):
    pass


class MessageUnavailable(SyncError):
    """A single message disappeared or is too large."""


class Blob(ctypes.Structure):
    _fields_=[("size",wintypes.DWORD),("data",ctypes.c_void_p)]


def protect(raw, decrypt=False):
    if os.name!="nt":
        raise SyncError("Local credential caching requires Windows.")
    buf=ctypes.create_string_buffer(raw)
    src=Blob(len(raw),ctypes.addressof(buf))
    dst=Blob()
    dll=ctypes.WinDLL("crypt32",use_last_error=True)
    fn=dll.CryptUnprotectData if decrypt else dll.CryptProtectData
    if not fn(ctypes.byref(src),None,None,None,None,1,ctypes.byref(dst)):
        raise SyncError("Cannot access credentials for this Windows user. Reconnect.")
    try:
        return ctypes.string_at(dst.data,dst.size)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.c_void_p(dst.data))


def save_auth(data):
    CACHE.parent.mkdir(exist_ok=True)
    tmp=CACHE.with_suffix(".tmp")
    tmp.write_bytes(protect(json.dumps(data).encode()))
    tmp.replace(CACHE)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args):
        return None


def request(endpoint,params,token=None):
    encoded=urllib.parse.urlencode(params)
    if token is None:
        req=urllib.request.Request(TOKEN,data=encoded.encode())
    else:
        req=urllib.request.Request(API+endpoint+"?"+encoded,headers={"Authorization":"Bearer "+token})
    try:
        with urllib.request.build_opener(NoRedirect).open(req,timeout=20) as response:
            raw=response.read(30*1024*1024+1)
        if len(raw)>30*1024*1024:
            raise MessageUnavailable("Message exceeds sync size limit.")
        result=json.loads(raw)
        if not isinstance(result,dict): raise ValueError
        return result
    except urllib.error.HTTPError as exc:
        exc.close()
        if exc.code==404 and endpoint.startswith("messages/"):
            raise MessageUnavailable("Message no longer exists.") from None
        reason={400:"Authorization invalid or expired. Reconnect.",401:"Session expired. Reconnect.",
                403:"Check Gmail API access, test users and read-only permissions.",429:"Too many requests. Retry later."}
        raise SyncError(f"Google HTTP {exc.code} · "+reason.get(exc.code,"Service unavailable. Retry later.")) from None
    except (OSError,ValueError):
        raise SyncError("Cannot reach Google or invalid response. Check network.") from None


def read_client(path):
    try:
        path=Path(path)
        if path.stat().st_size>65536: raise ValueError
        info=json.loads(path.read_text(encoding="utf-8-sig"))["installed"]
        cid,secret=info["client_id"],info["client_secret"]
        if not isinstance(cid,str) or not cid.endswith(".apps.googleusercontent.com") or not secret:
            raise ValueError
        return {"client_id":cid,"client_secret":secret}
    except (OSError,ValueError,TypeError,KeyError):
        raise SyncError("Choose a Google Cloud desktop OAuth client JSON file.") from None


def authorization_code(client):
    state=secrets.token_urlsafe(32)
    verifier=secrets.token_urlsafe(64)
    challenge=base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    result={}
    class Callback(http.server.BaseHTTPRequestHandler):
        def log_message(self,*args): pass
        def do_GET(self):
            parts=urllib.parse.urlsplit(self.path)
            args=urllib.parse.parse_qs(parts.query)
            if parts.path!="/" or args.get("state")!=[state]:
                self.send_error(404)
                return
            result["code"]=args.get("code",[""])[0]
            self.send_response(200)
            self.send_header("Content-Type","text/plain; charset=utf-8")
            self.send_header("Cache-Control","no-store")
            self.end_headers()
            self.wfile.write("Close this tab and return to Job Proto Hunt for the authorization result.".encode())
    class LocalServer(http.server.HTTPServer):
        def get_request(self):
            sock,addr=super().get_request()
            sock.settimeout(3)
            return sock,addr
    with LocalServer(("127.0.0.1",0),Callback) as server:
        redirect=f"http://127.0.0.1:{server.server_port}/"
        params=dict(client_id=client["client_id"],redirect_uri=redirect,response_type="code",
                    state=state,scope=SCOPE,code_challenge=challenge,code_challenge_method="S256",
                    access_type="offline",prompt="select_account consent")
        if not webbrowser.open_new_tab(AUTH+"?"+urllib.parse.urlencode(params)):
            raise SyncError("Cannot open default browser.")
        server.timeout=1
        deadline=time.monotonic()+150
        while not result and time.monotonic()<deadline:
            server.handle_request()
    if not result.get("code"): raise SyncError("Authorization cancelled or timed out. No new credentials saved.")
    return dict(client,code=result["code"],code_verifier=verifier,redirect_uri=redirect,
                grant_type="authorization_code")


def access(client_path=None):
    if client_path:
        client=read_client(client_path)
        params=authorization_code(client)
    else:
        try:
            client=json.loads(protect(CACHE.read_bytes(),True))
            params=dict(client,grant_type="refresh_token")
        except (OSError,ValueError,TypeError):
            raise SyncError("No valid Gmail authorization. Choose client JSON.") from None
    tokens=request("",params)
    if tokens.get("scope",SCOPE).split()!=[SCOPE] or not tokens.get("access_token"):
        raise SyncError("Gmail read-only permission not granted.")
    if tokens.get("refresh_token"):
        save_auth(dict(client,refresh_token=tokens["refresh_token"]))
    elif client_path:
        raise SyncError("Google No refresh credentials. Authorize again.")
    return tokens["access_token"]


def synchronize(path,label,days,limit,client_path=None,progress=None,extra_labels=None):
    from alert_ingest import ingest_alerts
    raw_labels=label if isinstance(label,(list,tuple)) else [label]
    if isinstance(extra_labels,str): extra_labels=[extra_labels]
    if extra_labels:
        try: raw_labels=[*raw_labels,*extra_labels]
        except TypeError: raw_labels=[label]
    labels=[]
    for value in raw_labels:
        if not isinstance(value,str):
            raise SyncError("Check label, date range and message limit.")
        name=value.strip()
        if name and name not in labels:
            labels.append(name)
    if not labels or days not in (1,7,30,90) or limit not in (25,100,500):
        raise SyncError("Check label, date range and message limit.")
    token=access(client_path)
    def get(resource,**params):
        return request(resource,params,token)
    response=get("labels",fields="labels(id,name,type)")
    available=response.get("labels",[]) if isinstance(response,dict) else []
    if not isinstance(available,list):
        available=[]
    by_name={}
    for item in available:
        if isinstance(item,dict) and item.get("type")=="user" and item.get("name"):
            by_name.setdefault(item["name"],item.get("id"))
    single=len(labels)==1
    missing=[name for name in labels if not by_name.get(name)]
    if single and missing:
        raise SyncError("Label not found. Check account and exact label name. No mail read.")
    label_ids={name:by_name[name] for name in labels if by_name.get(name)}
    if not label_ids:
        # 多标签全部缺失时保留授权/标签检查的失败结果，不读取邮件。
        raise SyncError("Label not found. Check account and exact label name. No mail read.")
    matched={}
    ids=[]
    seen_ids=set()
    limits_hit=[]
    label_notes=[]
    valid_ids=set()
    mid_labels={}
    label_degraded=bool(missing)
    for name in labels:
        if name in missing:
            label_notes.append(f"Label {name} · Custom label missing. Skipped")
            continue
        lid=label_ids[name]
        found=[]
        cursors=set()
        params=dict(labelIds=lid,q=f"newer_than:{days}d",fields="messages(id),nextPageToken")
        try:
            while len(found)<limit:
                page=get("messages",**params,maxResults=min(100,limit-len(found)))
                if not isinstance(page,dict):
                    raise ValueError("Invalid response")
                messages=page.get("messages",[])
                if not isinstance(messages,list):
                    raise ValueError("Invalid response")
                found.extend(m.get("id","") for m in messages
                             if isinstance(m,dict) and re.fullmatch("[a-zA-Z0-9_-]+",m.get("id","")))
                cursor=page.get("nextPageToken")
                if not cursor or cursor in cursors: break
                cursors.add(cursor)
                params["pageToken"]=cursor
        except Exception as exc:
            if single:
                raise
            matched[name]=[]
            label_degraded=True
            reason=str(exc) if isinstance(exc,SyncError) else type(exc).__name__
            label_notes.append(f"Label {name} · list failed: {reason}, Skipped ")
            continue
        found=found[:limit]
        matched[name]=found
        valid_ids.add(lid)
        label_notes.append(f"Label {name} · Last {days} days · Matched {len(found)} messages")
        if len(found)>=limit: limits_hit.append(name)
        for mid in found:
            mid_labels.setdefault(mid,set()).add(lid)
            if mid not in seen_ids:
                seen_ids.add(mid)
                ids.append(mid)
    failures=[]
    paused_ids=set()
    def raw(mid):
        if single:
            if failures: raise ValueError("Sync paused")
        elif mid_labels.get(mid,set()).intersection(paused_ids):
            raise ValueError("Label sync interrupted")
        try:
            item=get("messages/"+mid,format="raw",fields="raw,labelIds")
        except MessageUnavailable:
            raise ValueError("Message unavailable") from None
        except SyncError as exc:
            failures.append(str(exc))
            if not single:
                paused_ids.update(mid_labels.get(mid,set()))
            raise ValueError("Email request failed") from None
        current_ids=item.get("labelIds",[]) or []
        if not isinstance(current_ids,(list,tuple,set)): current_ids=[]
        if not valid_ids.intersection(current_ids): raise ValueError("Label changed")
        data=item.get("raw","")
        return base64.b64decode(data+"="*(-len(data)%4),altchars=b"-_",validate=True)
    if progress: progress(f"Matched {len(ids)} messages. Skipping processed emails and importing new jobs…")
    result=ingest_alerts(path,ids,raw)
    base_summary="Added {added} · Updated {updated} · Succeeded {processed} messages · Skipped {skipped} messages · Failed {failed} messages".format(**result)
    summary=base_summary
    if single:
        notes=[f"Label {labels[0]} · Last {days} days · Matched {len(matched[labels[0]])} messages",base_summary]
        if failures:
            summary="Sync interrupted · "+failures[0]
            notes.append(summary)
    else:
        notes=list(label_notes)
        notes.extend([f"After deduplication: {len(ids)} messages",base_summary])
        if label_degraded or failures or result.get("failed"):
            summary=base_summary+" · Partial failure"
            notes[-1]=summary
            if failures:
                notes.append("Could not fetch some labels · "+failures[0])
    if limits_hit: notes.append("Message limit reached. Increase it or shorten the date range.")
    return summary,notes+result["notes"]
