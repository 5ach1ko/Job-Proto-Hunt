"""Short-lived loopback bridge for one user-initiated batch."""
import http.server
import json
import secrets
import threading
import time
from pathlib import Path
import sqlite3
import hashlib
import re
import os
import subprocess
from tkinter import ttk, messagebox
import tkinter as tk

from library import Library
from jd_inbox import (archive, capture, refresh_capture, refresh_snapshot,
                       refresh_targets, stage, targets)

MANIFEST_PATH=Path(__file__).resolve().parent/"jd_extension"/"manifest.json"
_VERSION_RE=re.compile(r"[0-9]{1,6}(?:\.[0-9]{1,6}){0,3}\Z")
_UNKNOWN_VERSION="Unknown"


def _window_alive(window):
    if window is None:
        return False
    exists=getattr(window,"winfo_exists",None)
    if not callable(exists):
        return True
    try:
        return bool(exists())
    except tk.TclError:
        return False


def _focus_window(window):
    if window is None or not _window_alive(window):
        return False
    try:
        window.deiconify()
        window.lift()
        window.focus_set()
    except tk.TclError:
        return False
    return True


def _read_manifest_version(path=None):
    target=MANIFEST_PATH if path is None else path
    try:
        data=json.loads(Path(target).read_text(encoding="utf8"))
    except (OSError,ValueError,UnicodeError):
        return None
    if not isinstance(data,dict):
        return None
    version=data.get("version")
    if isinstance(version,str) and _VERSION_RE.fullmatch(version):
        return version
    return None


def _safe_version(value):
    if isinstance(value,str) and _VERSION_RE.fullmatch(value):
        return value
    return None


def _version_tuple(version):
    try:
        return tuple(int(part) for part in version.split("."))
    except (AttributeError,ValueError):
        return None


def _version_matches(value):
    return _safe_version(EXTENSION_VERSION) is not None and isinstance(value,str) and value==EXTENSION_VERSION


def _version_mismatch_message(actual):
    safe=_safe_version(actual)
    shown=safe or _UNKNOWN_VERSION
    expected=EXTENSION_VERSION if _safe_version(EXTENSION_VERSION) else _UNKNOWN_VERSION
    a=_version_tuple(safe)
    e=_version_tuple(expected)
    newer=False
    if a and e:
        size=max(len(a),len(e))
        newer=a+(0,)*(size-len(a))>e+(0,)*(size-len(e))
    if newer:
        advice="Extension is newer. Close all desktop instances and run Start.bat again. Do not downgrade the extension."
    else:
        advice=f"In Edge extensions, reload {expected} before starting."
    return f"Version mismatch. Desktop expects {expected}, installed extension: {shown}.{advice}"


def _desktop_manifest_problem():
    disk=_read_manifest_version()
    if disk is None:
        return "Cannot read jd_extension/manifest.json. Check files and run Start.bat again."
    if disk!=EXTENSION_VERSION:
        return (f"Desktop outdated. Expected extension {EXTENSION_VERSION}, , disk version {disk}."
                "Close all desktop instances and run Start.bat again.")
    return None


EXTENSION_VERSION=_read_manifest_version() or _UNKNOWN_VERSION
REASONS={"focus":"Check that the job page is open and ready",
         "changed":"The extraction tab moved or navigated away",
         "missing":"Page is missing About the job","ambiguous":"Multiple description sections",
         "boundary":"Cannot locate end of description","folded":"More Description collapsed or truncated",
         "short":"Description too short or includes unrelated content","unstable":"Description still changing",
         "script":"Cannot read page. Check site permissions and redirects",
         "page":"Description unavailable or cannot expand","mismatch":"Job ID mismatch","timeout":"Page load timed out",
         "access":"Sign-in or verification required","permission":"Check extension permissions and sign-in",
         "invalid":"Incomplete or duplicate description, or job changed","tab":"Extraction tab closed"}


class Bridge(http.server.ThreadingHTTPServer):
    daemon_threads=True

    def __init__(self,path,items,refresh=False):
        super().__init__(("127.0.0.1",0),Handler)
        self.path=path
        self.items=items
        self.refresh=bool(refresh)
        self.host=f"127.0.0.1:{self.server_port}"
        self.origin="http://"+self.host
        self.key=secrets.token_hex(32)
        self.challenge=hashlib.sha256(self.key.encode()).hexdigest()
        self.client=None
        self.lock=threading.Lock()
        self.page_key=secrets.token_hex(32)
        self.landing=False
        self.steps=[]
        self.connect_path=f"/connect/{items[0][1]}/{self.challenge}"
        self.phase="Waiting for Edge extension"
        self.mode="Targeted refresh" if self.refresh else "Start directly"
        self.url=f"https://www.linkedin.com/jobs/view/{items[0][1]}/#jph-{self.server_port}-{self.challenge}"
        self.closed=threading.Event()
        self.index=self.saved=self.archived=self.skipped=self.streak=0
        self.touched=[]
        self.saved_jobs=[]
        self.skipped_ids=[]
        self.notes=[]
        self.failures=[]
        self.snapshots={}
        if self.refresh:
            self._load_snapshots()
        self.reason=""
        self.ticket=""
        self.version="Disconnected"
        self.record_error=self.worker_error=""
        self.deadline=time.monotonic()+45
        self.timeout=.25

    def _load_snapshots(self):
        snapshots={}
        try:
            with Library(self.path) as db:
                for jid,sid in self.items:
                    if jid in snapshots:
                        continue
                    try:
                        job=db.detail(jid)
                    except KeyError:
                        snapshots[jid]=None
                    else:
                        snapshots[jid]=refresh_snapshot(job)
        except (sqlite3.Error,OSError):
            snapshots={jid:None for jid,_ in self.items}
        self.snapshots=snapshots

    def set_snapshots(self,jobs):
        """Use the UI's original visible snapshots instead of re-reading the DB."""
        if not self.refresh:
            return
        snapshots={}
        for job in jobs:
            if not isinstance(job,dict):
                continue
            jid=job.get("job_id")
            if isinstance(jid,str) and jid not in snapshots:
                snapshots[jid]=refresh_snapshot(job)
        self.snapshots=snapshots

    def get_request(self):
        sock,addr=super().get_request()
        sock.settimeout(4)
        return sock,addr

    def handle_error(self,*args):
        self.stop("Local connection lost. Restart batch.")

    def stop(self,reason="Paused"):
        if not self.closed.is_set():
            self.reason=reason.rstrip(".")
            self.closed.set()

    def mark(self,label):
        self.phase=label
        if not self.steps or self.steps[-1]!=label:
            self.steps.append(label)

    def progress(self):
        return dict(saved=self.saved,archived=self.archived,skipped=self.skipped,total=len(self.items),
                    failed=len(self.notes),
                    remaining=max(0,len(self.items)-self.index),
                    lastError=self.notes[-1][1] if self.notes else "")

    def summary(self):
        if self.refresh:
            return "Refreshed {saved} / {total}   ·   Archived {archived}   ·   Skipped {skipped}   ·   Failed, retry needed {failed}   ·   No response yet {remaining}".format(**self.progress())
        return "Saved successfully {saved} / {total}   ·   Archived {archived}   ·   Skipped {skipped}   ·   Failed, retry needed {failed}   ·   No response yet {remaining}".format(**self.progress())

    def record(self):
        if str(self.path)==":memory:": return
        try:
            path=Path(self.path).with_name("jd-diagnostics.json")
            history=json.loads(path.read_text(encoding="utf8")) if path.exists() else []
            if not isinstance(history,list): history=[]
            failed_ids=[sid for sid,_ in self.failures]
            skipped_ids=list(self.skipped_ids)
            unattempted_ids=[sid for _,sid in self.items[max(0,self.index):]]
            history.append(dict(extension=self.version,mode=self.mode,phase=self.phase,steps=self.steps[-12:],time=time.strftime("%Y-%m-%d %H:%M:%S"),reason=self.reason,
                                errors=[r for _,r in self.notes],failed_ids=failed_ids,
                                failures=[dict(id=sid,reason=reason) for sid,reason in self.failures],
                                skipped_ids=skipped_ids,
                                unattempted_ids=unattempted_ids,**self.progress()))
            tmp=path.with_suffix(".tmp")
            tmp.write_text(json.dumps(history[-10:],ensure_ascii=False,indent=2),encoding="utf8")
            tmp.replace(path)
        except (OSError,ValueError) as exc:
            self.record_error="Could not save diagnostics: "+str(exc)

    def run(self):
        try:
            while not self.closed.is_set():
                self.handle_request()
                if time.monotonic()>self.deadline:
                    spot=f"Job {self.index+1}/{len(self.items)}: "
                    if self.client:
                        self.stop(spot+"Connected but no description after 75 seconds. Check the job page.")
                    else:
                        self.stop(spot+"Timed out after 45 seconds. In this Edge profile enable "+EXTENSION_VERSION+" and site permissions.")
        finally:
            self.server_close()
            with self.lock:
                self.record()

    def version_mismatch(self,actual):
        self.version=_safe_version(actual) or _UNKNOWN_VERSION
        self.stop(_version_mismatch_message(actual))
        return self.reason

    def dispatch(self,data):
        if self.closed.is_set():
            return dict(done=True,reason=self.reason,**self.progress())
        if self.ticket:
            if data.get("ticket")!=self.ticket: raise ValueError
            jid,sid=self.items[self.index]
            error=data.get("error")
            closed=data.get("closed") is True
            if data.get("id")!=sid:
                error="mismatch"
                closed=False
            if error in ("focus","changed","tab","access","permission"):
                self.stop(REASONS[error]+", Paused")
                return dict(done=True,reason=self.reason,**self.progress())
            if not error and closed:
                try:
                    with Library(self.path) as db:
                        archived=archive(db,jid,sid)
                except (ValueError,KeyError,UnicodeError):
                    error="invalid"
                except sqlite3.Error:
                    self.stop("Cannot write to library. Paused.")
                    return dict(done=True,reason=self.reason,**self.progress())
                else:
                    if archived:
                        self.archived+=1
                        self.touched.append(jid)
                    else:
                        self.skipped+=1
                        self.skipped_ids.append(sid)
                    self.streak=0
            elif not error:
                body=data.get("body")
                try:
                    if not isinstance(body,str): raise ValueError
                    with Library(self.path) as db:
                        if self.refresh:
                            refresh_capture(db,jid,sid,body,self.snapshots.get(jid))
                        else:
                            capture(db,jid,sid,body)
                except (ValueError,KeyError,UnicodeError):
                    error="invalid"
                except sqlite3.Error:
                    self.stop("Cannot write to library. Paused.")
                    return dict(done=True,reason=self.reason,**self.progress())
                if not error:
                    self.saved+=1
                    self.touched.append(jid)
                    self.saved_jobs.append(jid)
                    self.streak=0
            if error:
                if not isinstance(error,str) or error not in REASONS: error="page"
                self.notes.append((jid,REASONS[error]))
                self.failures.append((sid,REASONS[error]))
                self.streak+=1
            if self.index==0 and self.client:
                self.mark("Extension "+self.version+" Connected. First result received")
            self.index+=1
            self.ticket=""
            if self.streak>=3:
                self.stop("Paused after three failures")
        elif data.get("start") is not True:
            raise ValueError
        elif not _version_matches(data.get("version")):
            self.version_mismatch(data.get("version"))
            return dict(done=True,reason=self.reason,**self.progress())
        else:
            self.version=EXTENSION_VERSION
        if self.index==len(self.items): self.stop("Batch finished with failures" if self.notes else "Extraction complete")
        if self.closed.is_set():
            return dict(done=True,reason=self.reason,**self.progress())
        self.ticket=secrets.token_hex(16)
        self.deadline=time.monotonic()+75
        return dict(ticket=self.ticket,id=self.items[self.index][1],current=self.index+1,**self.progress())


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self,*args): pass

    def reply(self,status,body=b"",mime="application/json"):
        self.send_response(status)
        self.send_header("Content-Type",mime+"; charset=utf-8")
        self.send_header("Cache-Control","no-store")
        self.send_header("Content-Security-Policy","default-src 'none'; connect-src 'self'; frame-ancestors 'none'")
        self.send_header("Referrer-Policy","no-referrer")
        self.send_header("Content-Length",str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        s=self.server
        if self.path!=s.connect_path or self.headers.get("Host")!=s.host or s.client:
            return self.reply(404)
        s.landing=True
        s.mark("Edge opened. Waiting for extension")
        self.reply(200,(f"""<!doctype html><meta name="jph-session" content="{s.page_key}"><html lang="en"><meta charset="UTF-8"><title>JPH · Edge</title>
        <h2>Job Proto Hunt · Connection check</h2>
        <p id="jph-check">Edge opened. No extension detected. Go to edge://extensions and enable Job Proto Hunt version {EXTENSION_VERSION},  with local and LinkedIn access.</p>
        <p>This tab will open the first job automatically.</p></html>""").encode(),"text/html")

    def do_POST(self):
        s=self.server
        try:
            length=int(self.headers.get("Content-Length","0"))
            if not 0<length<=1000000: raise ValueError
            payload=self.rfile.read(length)
        except (ValueError,OSError):
            return self.reply(400)
        with s.lock:
            if s.closed.is_set(): return self.reply(410)
            self.submit(payload)

    def submit(self,payload):
        s=self.server
        origin=self.headers.get("Origin","")
        claim=self.path=="/claim" and s.client is None
        supplied=self.headers.get("X-JPH","").encode()
        ext=bool(re.fullmatch(r"chrome-extension://[a-p]{32}",origin))
        local=(s.landing and origin==s.origin and secrets.compare_digest(supplied,s.page_key.encode()))
        signed=(origin==s.client and ext and secrets.compare_digest(supplied,s.key.encode()))
        allowed=((claim and ext and secrets.compare_digest(supplied,s.challenge.encode())) or
                 (self.path in ("/step","/pulse") and signed) or
                 (self.path in ("/ready","/attach","/fault") and local))
        if (not allowed or self.headers.get("Host")!=s.host or self.headers.get("Content-Type")!="application/json"):
            if self.path=="/pulse" and secrets.compare_digest(supplied,s.key.encode()):
                s.mark("Worker responded but source verification failed")
            return self.reply(403)
        try:
            data=json.loads(payload)
            if not isinstance(data,dict): raise ValueError
            if self.path=="/fault":
                if data.get("code")=="version":
                    s.version_mismatch(data.get("version"))
                    return self.reply(200,b'{}')
                reasons={"worker":"Worker unavailable. Reload extension in Edge",
                         "link":"Local access failed. Check extension permissions",
                         "navigate":"Connected but navigation failed",
                         "version":f"Version mismatch. Reload {EXTENSION_VERSION}"}
                reason=reasons.get(data.get("code"),"Connection check incomplete. Restart task")
                s.mark(reason)
                s.stop(reason)
                return self.reply(200,b'{}')
            if self.path=="/ready":
                if s.client: return self.reply(409)
                if not _version_matches(data.get("version")):
                    reason=s.version_mismatch(data.get("version"))
                    return self.reply(409,json.dumps(dict(done=True,reason=reason),ensure_ascii=False).encode())
                s.version=EXTENSION_VERSION
                s.mark("Page ready. Waiting for worker")
                return self.reply(200,b'{"ok":true}')
            if self.path=="/attach":
                identity=data.get("extension")
                if s.client or not _version_matches(s.version) or not isinstance(identity,str) or not re.fullmatch("[a-p]{32}",identity):
                    return self.reply(409)
                s.mark("Worker connected. Checking data channel")
                result=s.dispatch(dict(start=True,version=EXTENSION_VERSION))
                s.client="chrome-extension://"+identity
                result["sessionKey"]=s.key
                return self.reply(200,json.dumps(result).encode())
            if self.path=="/pulse":
                if not s.ticket or data.get("ticket")!=s.ticket: return self.reply(403)
                s.mark("Extension "+s.version+" Connected. Opening job page")
                return self.reply(200,b'{"ok":true}')
            if claim and (data.get("start") is not True or data.get("id")!=s.items[0][1]):
                raise ValueError
            result=s.dispatch(data)
            if claim and not result.get("done"):
                s.client=origin
                s.mark("Extension "+s.version+" Connected")
                result["sessionKey"]=s.key
        except (ValueError,RecursionError):
            return self.reply(400)
        self.reply(200,json.dumps(result).encode())


def open_edge(url):
    for root in ("ProgramFiles(x86)","ProgramFiles","LOCALAPPDATA"):
        if os.getenv(root):
            edge=Path(os.environ[root])/"Microsoft/Edge/Application/msedge.exe"
            if edge.is_file():
                subprocess.Popen([str(edge),url],close_fds=True)
                return True
    return False


def launch(batch,setup,extra,check=False,refresh=False):
    page=batch.page
    parent=setup if setup is not None else page
    current=getattr(page,"_auto_jd_progress",None)
    if current:
        existing=current.get("win")
        if existing is not None and _window_alive(existing):
            if setup is not None:
                if _window_alive(setup):
                    setup.destroy()
                setup=None; parent=page
            if not current.get("done"):
                if _focus_window(existing):
                    return
            try:
                existing.destroy()
            except tk.TclError:
                existing=None
        if getattr(page,"_auto_jd_progress",None) is current:
            server=current.get("server")
            if server is not None:
                server.stop("Session expired")
            del page._auto_jd_progress
    if setup is None and _focus_window(getattr(page,"_jd_setup_window",None)):
        return
    if _focus_window(getattr(page,"_jd_dialog",None)):
        return
    problem=_desktop_manifest_problem()
    if problem:
        return messagebox.showerror("Restart desktop app",problem,parent=parent)
    items=refresh_targets(batch.visible) if refresh else targets(batch.visible,extra)
    if not items:
        if refresh:
            return messagebox.showinfo("Refresh LinkedIn JD","No eligible unapplied LinkedIn jobs to refresh.",parent=parent)
        return messagebox.showinfo("Auto-fetch","No LinkedIn jobs to fetch. Confirm previous previews in the batch window.",parent=parent)
    try: server=Bridge(page.path,items,refresh=refresh)
    except OSError:
        return messagebox.showerror("Start failed","Could not establish local connection.",parent=parent)
    if refresh:
        server.set_snapshots(batch.visible)
    if setup is not None and _window_alive(setup):
        setup.destroy()
    win=tk.Toplevel(page)
    win.title("LinkedIn JD Refresh" if refresh else "LinkedIn Auto-fetch")
    frame=ttk.Frame(win,padding=22)
    frame.pack()
    status=ttk.Label(frame,text="Connecting to extension…",wraplength=490)
    status.pack(anchor="w")
    progress=ttk.Progressbar(frame,length=460,maximum=len(items))
    progress.pack(pady=14)
    detail=ttk.Label(frame,text="Keep Edge running. The extension reads in the background.",wraplength=460)
    detail.pack(anchor="w")
    controls=ttk.Frame(frame)
    controls.pack(fill="x",pady=(16,0))
    pause=ttk.Button(controls,text="Pause",command=server.stop)
    pause.pack(side="right")
    state={"win":win,"server":server,"done":False}
    page._auto_jd_progress=state
    after_id=None
    def close():
        win.destroy()
    def on_close():
        if state["done"]:
            close()
            return
        server.stop("Paused")
        status.config(text="Stopping after the current step…")
    def on_destroy(event):
        nonlocal after_id
        if event.widget is not win:
            return
        server.stop("Window closed")
        if getattr(page,"_auto_jd_progress",None) is state:
            del page._auto_jd_progress
        if after_id is not None:
            pending,after_id=after_id,None
            win.after_cancel(pending)
    win.protocol("WM_DELETE_WINDOW",on_close)
    win.bind("<Destroy>",on_destroy)
    def work():
        try:
            server.run()
        except Exception as exc:
            server.worker_error=str(exc) or type(exc).__name__
            server.stop("Background connection error: "+server.worker_error)
    worker=threading.Thread(target=work,daemon=True)
    worker.start()
    if check: server.mode="Targeted refresh · Connect first" if refresh else "Connect first"
    try: opened=open_edge(server.origin+server.connect_path if check else server.url)
    except OSError: opened=False
    if not opened: server.stop("Cannot start Microsoft Edge.")
    def show_failure(message):
        state["done"]=True
        status.config(text=message)
        detail.config(text="Click Close to end this task.")
        pause.config(text="Close",command=close)
        win.protocol("WM_DELETE_WINDOW",close)
    def poll():
        nonlocal after_id
        after_id=None
        try:
            progress["value"]=server.saved
            summary=server.summary()
            status.config(text=summary)
            if worker.is_alive():
                hint="Keep Edge open" if check else ("The extension reads in the background and replaces descriptions on success. If unresponsive, pause and select Connect first" if refresh else "Background scan. If unresponsive, pause and choose Connect first")
                detail.config(text=server.phase+" · "+hint)
                index=server.index
                if server.ticket and index<len(items) and "Connected" in server.phase:
                    job=page.jobs.get(items[index][0]) or {}
                    detail.config(text=server.phase+" · "+job.get("title","Job")+" · Reading in the background")
                after_id=win.after(250,poll)
                return
            page.reload()
            error="Last failure: "+server.notes[-1][1]+"." if server.notes else ""
            if server.worker_error:
                error="Background connection error: "+server.worker_error+"."+error
            if server.record_error:
                error+=server.record_error+"."
            if server.saved:
                prefix="Refresh results" if refresh else "Fetch results"
                tail=prefix+"Confirmed descriptions saved. View and match in the library."
            elif server.archived:
                tail="Expired jobs moved to Archived."
            elif server.skipped:
                tail=f"Skipped {server.skipped} jobs. Status unchanged."
            elif refresh:
                tail="No jobs updated."
            else:
                tail="No jobs saved."
            detail.config(text=server.reason+"."+error+tail)
            page.notes=[server.reason,summary]+[(page.jobs.get(jid) or {}).get("title","Job")+" · "+reason for jid,reason in server.notes]
            page.footer.config(text=summary+"  ·  See import report")
            state["done"]=True
            pause.config(text="Done",command=close)
            win.protocol("WM_DELETE_WINDOW",close)
            if server.saved_jobs:
                def view():
                    close()
                    jid=server.saved_jobs[-1]
                    if jid not in page.tree.get_children():
                        page.reset()
                    page.reload(jid)
                ttk.Button(controls,text="View jobs",command=view).pack(side="left")
            elif server.archived:
                def view_archived():
                    messagebox.showinfo(
                        "Job archived",
                        "All successful jobs are under Archived.",
                        parent=win)
                ttk.Button(controls,text="View jobs",command=view_archived).pack(side="left")
        except Exception as exc:
            message="Display refresh error: "+(str(exc) or type(exc).__name__)
            server.stop(message)
            show_failure(message)
    poll()
