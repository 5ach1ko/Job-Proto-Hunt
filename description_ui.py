"""Review one job description without sending local records to any API."""
import queue
import sqlite3
import time
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText
from pathlib import Path
import webbrowser

from job_description import LIMIT, fetch, from_html, from_text, public_url, validate
from library import domain, BRANDS
from screening import screen
from linkedin_import import permalink, read_new_copy, saved_page, selected_body, sequence, unpack_copy

try:
    import preferences
except ImportError:
    class _Preferences:
        _values={}
        @classmethod
        def get(cls,name,default=""): return cls._values.get(name,default)
        @classmethod
        def set_value(cls,name,value): cls._values[name]=str(value)
        @classmethod
        def initial_dir(cls,name):
            value=cls._values.get(name,"")
            return value if value and Path(value).is_dir() else ""
    preferences=_Preferences()

PREF_JD_FILE="description.jd_file_dir"


def _window_alive(window):
    try:
        return bool(window.winfo_exists())
    except tk.TclError:
        return False


def _focus_existing_dialog(parent):
    win=getattr(parent,"_jd_dialog",None)
    if win is None:
        return None
    if not _window_alive(win):
        if getattr(parent,"_jd_dialog",None) is win:
            delattr(parent,"_jd_dialog")
        return None
    try:
        win.deiconify()
        win.lift()
        win.focus_set()
    except tk.TclError:
        if getattr(parent,"_jd_dialog",None) is win:
            delattr(parent,"_jd_dialog")
        return None
    return win


class DescriptionDialog(tk.Toplevel):
    def __new__(cls,parent,job,batch=None):
        existing=_focus_existing_dialog(parent)
        if existing is not None:
            return existing
        return super().__new__(cls)

    def __init__(self, parent, job, batch=None):
        if getattr(self,"_jph_initialized",False):
            return
        self._jph_initialized=True
        super().__init__(parent)
        self.batch=batch
        self.parent=parent
        self.job=dict(job)
        self.job_id=self.job["job_id"]
        self.candidate=None
        self.wait_id=None
        self._closed=False
        self._receiving=False
        self._downloading=False
        self._auto_after=None
        self._download_after=None
        self.title("Get JD  ·  About the job")
        self.transient(parent.winfo_toplevel())
        parent._jd_dialog=self
        self.bind("<Destroy>",self._on_destroy,add="+")
        self.minsize(720,540)
        form=ttk.Frame(self,padding=16)
        form.pack(fill="both",expand=True)
        form.columnconfigure(0,weight=1)
        form.rowconfigure(6,weight=1)
        title=f"{job['title']}  ·  {job['company']}  ·  {job['location']}"
        ttk.Label(form,text=title,font=("Microsoft YaHei UI",12,"bold"),wraplength=720).grid(row=0,sticky="w")
        ttk.Label(form,text="Employer URL · Selected public BMW Careers, Greenhouse and Lever pages").grid(row=1,sticky="w",pady=(12,4))
        entry=ttk.Frame(form)
        entry.grid(row=2,sticky="ew")
        links=[s[k] for s in job["sources"] for k in ("source_url","apply_url")]
        self.url=ttk.Entry(entry,width=64)
        self.url.pack(side="left",expand=True,fill="x")
        default=next((v for v in [job.get('jd_page',''),job['apply_url'],*links] if public_url(v)),"")
        self.url.insert(0,default)
        bar=ttk.Frame(form)
        bar.grid(row=4,sticky="ew",pady=6)
        self.buttons=[]
        def action(group,label,fn):
            b=ttk.Button(group,text=label,command=fn)
            b.pack(side="left",padx=4)
            self.buttons.append(b)
        action(entry,"Read posting",self.download)
        ttk.Label(form,text="Expand See more, select About the job and its text, then press Ctrl+C,  or click the JD extension.",
                  wraplength=710).grid(row=3,sticky="w",pady=(10,0))
        for s in job["sources"]:
            if s["source"]=="linkedin" and s["source_id"].isascii() and s["source_id"].isdigit():
                action(bar,"LinkedIn · Open & capture copy",lambda sid=s["source_id"]:self.receive(sid))
                continue
            url=s.get("source_url") or s.get("apply_url") or ""
            if domain(url):
                action(bar,"Open "+BRANDS.get(s["source"],"Original post"),lambda url=url:self.open_post(url))
        action(bar,"Read clipboard",self.clip)
        action(bar,"Import page / TXT",self.local)
        self.stop=ttk.Button(bar,text="Stop listening",command=self.stop_wait)
        self.status=ttk.Label(form,text="Waiting. Existing description stays until confirmation.",wraplength=710,foreground="#006957")
        self.status.grid(row=5,sticky="w",pady=(4,7))
        self.body=ScrolledText(form,width=80,height=15,wrap="word",font=("Microsoft YaHei UI",10),spacing3=4)
        self.body.grid(row=6,sticky="nsew")
        self.body.config(state="disabled")
        bottom=ttk.Frame(form)
        bottom.grid(row=7,sticky="ew",pady=(10,0))
        self.verified=tk.BooleanVar(value=False)
        ttk.Checkbutton(bottom,text="I checked the job, location and full description",variable=self.verified,
                        command=self.toggle).pack(side="left")
        self.save=ttk.Button(bottom,text="Save and rescreen",command=self.commit,state="disabled")
        self.save.pack(side="right")
        ttk.Button(bottom,text="Pause" if batch else "Cancel",command=self.destroy).pack(side="right",padx=6)
        if batch:
            self.title(f"Fill JD  ·  {batch.total-len(batch.ids)+1} / {batch.total}  ·  {job['company']}")
            self.save.configure(text="Save & next")
            ttk.Button(bottom,text="Skip",command=lambda:batch.advance(self)).pack(side="right")
            if batch.last:
                ttk.Button(bottom,text="Undo last",command=lambda:batch.undo(self)).pack(side="right",padx=4)
        if job.get("jd_preview") and job["jd_label"]!="Confirmed":
            from job_description import Candidate
            page=job["jd_page"]
            if page.startswith("https://www.linkedin.com/jobs/view/"):
                self.preview(Candidate(job["jd_preview"],"LinkedIn Auto-fetch",canonical=page),page)
            else:
                self.preview(Candidate(job["jd_preview"],"Employer preview",job["title"],job["company"]),page)

    def _on_destroy(self,event):
        if event.widget is not self:
            return
        self._closed=True
        self._receiving=False
        self._downloading=False
        self._cancel_after("wait_id")
        self._cancel_after("_auto_after")
        self._cancel_after("_download_after")
        if getattr(self.parent,"_jd_dialog",None) is self:
            delattr(self.parent,"_jd_dialog")

    def _cancel_after(self,name):
        pending=getattr(self,name,None)
        setattr(self,name,None)
        if pending is None:
            return
        try:
            self.after_cancel(pending)
        except tk.TclError:
            return

    def _original_job_state(self):
        if self.job.get("deleted"):
            return "deleted"
        db=getattr(self.parent,"db",None)
        detail=getattr(db,"detail",None)
        current=None
        if callable(detail):
            try:
                current=detail(self.job_id)
            except KeyError:
                return "missing"
            except (ValueError,OSError,sqlite3.Error):
                return "error"
        if not isinstance(current,dict):
            jobs=getattr(self.parent,"jobs",None)
            current=jobs.get(self.job_id) if isinstance(jobs,dict) else None
            if not isinstance(current,dict):
                return "ok"
        if current.get("deleted"):
            return "deleted"
        for key in ("title","company","location","company_address","apply_url","jd","jd_label","updated_at"):
            if key in self.job and key in current and self.job[key]!=current[key]:
                return "changed"
        return "ok"

    def _blocked_state(self):
        state=self._original_job_state()
        if state=="deleted":
            return "Cannot fetch or edit descriptions for deleted jobs."
        if state=="missing":
            return "Job missing. Reopen."
        if state=="changed":
            return "Job changed during preview. Reopen it."
        if state=="error":
            return "Cannot verify job status. Reopen."
        return ""

    def schedule_auto_receive(self,sid):
        if self._closed or not _window_alive(self):
            return
        self._cancel_after("_auto_after")
        def run():
            self._auto_after=None
            if self._closed or not _window_alive(self):
                return
            self.receive(sid,True)
        try:
            self._auto_after=self.after(100,run)
        except tk.TclError:
            self._auto_after=None

    def toggle(self):
        self.save.configure(state="normal" if self.verified.get() and self.candidate else "disabled")

    def stop_wait(self):
        self._cancel_after("wait_id")
        self._receiving=False
        if self._closed:
            return
        self.stop.pack_forget()
        for w in [self.url,*self.buttons]: w.configure(state="normal")
        self.status.config(text="Stopped listening. Job unchanged.")

    def receive(self,sid,automatic=False):
        if self._closed or not _window_alive(self):
            return
        if self._receiving:
            if not automatic:
                self.lift()
            return
        if automatic and self.candidate:
            return
        allowed=[s["source_id"] for s in self.job.get("sources",[])
                 if s.get("source")=="linkedin"
                 and isinstance(s.get("source_id"),str)
                 and s["source_id"].isascii() and s["source_id"].isdigit()]
        if sid not in allowed:
            return self.fail("Wrong LinkedIn posting. Reopen.")
        reason=self._blocked_state()
        if reason:
            return self.fail(reason)
        self._receiving=True
        if not automatic and not messagebox.askokcancel("Capture next copy",
            "Opening LinkedIn job "+sid+", Waiting for one copy for up to 90 seconds.\n"
            "Expand and select the description, then press Ctrl+C.Local preview only. No automatic save or upload.",parent=self):
            self._receiving=False
            return
        previous=sequence()
        try: opened=webbrowser.open_new_tab(permalink(sid))
        except (OSError,webbrowser.Error): opened=False
        if not opened:
            self._receiving=False
            return self.fail("Open the original post manually.")
        self.clear()
        for w in [self.url,*self.buttons]: w.configure(state="disabled")
        self.stop.pack(side="left",padx=4)
        end=time.monotonic()+90
        def poll():
            self.wait_id=None
            if self._closed:
                return
            remaining=end-time.monotonic()
            if remaining<=0:
                self.stop_wait()
                return self.fail("Timed out. Listen again or use the clipboard.")
            try:
                result=read_new_copy(previous)
                if result is not None:
                    self.stop_wait()
                    reason=self._blocked_state()
                    if reason:
                        return self.fail(reason)
                    source_id,text=result
                    self.preview(selected_body(text,source_id,sid))
                    self.lift()
                    return
            except (ValueError,OSError) as exc:
                self.stop_wait()
                return self.fail(str(exc))
            if self._closed:
                return
            self.status.config(text=f"Waiting for one copy  ·  {int(remaining)+1} seconds · LinkedIn job only: {sid}",foreground="#006957")
            try:
                self.wait_id=self.after(300,poll)
            except tk.TclError:
                self.stop_wait()
        poll()

    def open_post(self,url):
        if self._closed or not _window_alive(self) or self._receiving:
            return
        if domain(url) and messagebox.askyesno("Open post","You are about to visit "+domain(url),parent=self):
            webbrowser.open_new_tab(url)

    def clear(self):
        self.candidate=None
        self.verified.set(False)
        self.toggle()
        self.body.config(state="normal")
        self.body.delete("1.0","end")
        self.body.config(state="disabled")

    def fail(self,msg):
        self.clear()
        self.status.config(text=msg,foreground="#a43f26")

    def preview(self,candidate,page=""):
        reason=self._blocked_state()
        if reason:
            return self.fail(reason)
        self.clear()
        try:
            validate(candidate,self.job)
        except ValueError as exc:
            return self.fail(str(exc))
        self.candidate=candidate
        self.page=page
        self.body.config(state="normal")
        self.body.insert("1.0",candidate.body)
        self.body.config(state="disabled")
        a=screen(dict(self.job,jd=candidate.body,jd_label="Confirmed"))
        summary=f"{candidate.origin}  ·  {len(candidate.body)} characters · Eligibility {a['identity']}  ·  {a['decision']}"
        if a["work_rights_evidence"]:
            summary+="\nWork rights ·  "+a["work_rights_evidence"][0][:160]
        if not candidate.title: summary+="\nCheck the title against the original post."
        if len(candidate.body)<300: summary+="\nShort text. Check for an incomplete description."
        self.status.config(text=summary,foreground="#006957")

    def clip(self):
        try:
            text=self.clipboard_get()
            if len(text)>LIMIT: raise ValueError("Clipboard too large.")
            if text.startswith("JPH-LINKEDIN-V1"):
                sid=next((s["source_id"] for s in self.job["sources"] if s["source"]=="linkedin"
                          and text.split("\n",1)[0].strip()=="JPH-LINKEDIN-V1 "+s["source_id"]),"")
                return self.preview(selected_body(unpack_copy(text,sid),sid,sid))
            self.preview(from_text(text))
        except tk.TclError: self.fail("No clipboard text.")
        except ValueError as exc: self.fail(str(exc))

    def local(self):
        name=filedialog.askopenfilename(parent=self,initialdir=preferences.initial_dir(PREF_JD_FILE),
            filetypes=[("Job pages and text","*.html *.htm *.mhtml *.mht *.txt")])
        if not name: return
        preferences.set_value(PREF_JD_FILE,str(Path(name).parent))
        try:
            p=Path(name)
            if p.stat().st_size>LIMIT: raise ValueError("File exceeds 6 MB. Copy only the description.")
            ext=p.suffix.lower()
            self.preview(from_text(p.read_text(encoding="utf-8-sig"),"Local text") if ext==".txt"
                         else saved_page(p.read_bytes(),self.job,ext in (".mht",".mhtml")))
        except (OSError,UnicodeError): self.fail("Cannot read file. Use UTF-8 HTML or text.")
        except (ValueError,RecursionError) as exc: self.fail(str(exc))

    def download(self):
        if self._closed or self._downloading:
            return
        url=self.url.get().strip()
        if not public_url(url): return self.fail("Cannot fetch this URL. Open the post, expand it and copy the description.")
        self._downloading=True
        self.clear()
        self.status.config(text="Reading "+domain(public_url(url))+" …",foreground="#006957")
        for w in [self.url,*self.buttons]: w.configure(state="disabled")
        q=queue.Queue()
        def worker():
            try: q.put(fetch(url))
            except ValueError as exc: q.put(str(exc))
            except Exception: q.put("Could not parse page. Data unchanged.")
        def poll():
            self._download_after=None
            if self._closed:
                self._downloading=False
                return
            if q.empty():
                try:
                    self._download_after=self.after(100,poll)
                except tk.TclError:
                    self._download_after=None
                    self._downloading=False
                return
            self._downloading=False
            for w in [self.url,*self.buttons]: w.configure(state="normal")
            result=q.get()
            if isinstance(result,str): return self.fail(result)
            self.preview(result,public_url(url))
        threading.Thread(target=worker,daemon=True).start()
        try:
            self._download_after=self.after(100,poll)
        except tk.TclError:
            self._download_after=None
            self._downloading=False

    def commit(self):
        if not self.candidate or not self.verified.get(): return
        j=self.job
        reason=self._blocked_state()
        if reason:
            return self.fail(reason)
        if j["jd_label"]=="Confirmed" and not messagebox.askyesno("Replace confirmed JD","Replace the existing full description?",parent=self):
            return
        try:
            before=self.batch.snapshot(self.job_id) if self.batch else None
            self.parent.db.confirm_description(j,self.candidate,self.page)
        except (KeyError,ValueError, OSError, sqlite3.Error) as exc:
            return self.fail(str(exc))
        self.parent.reload(self.job_id)
        self.parent.footer.config(text="Full description saved and rescreened ·  "+j["title"])
        if self.batch: return self.batch.advance(self,before)
        self.destroy()
