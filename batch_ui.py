"""One local batch, checkpointed independently from the user's current filters."""
import json
import sqlite3
import tkinter as tk
from tkinter import ttk, messagebox
from pathlib import Path
import os

from jd_queue import plan, remaining
from description_ui import DescriptionDialog
from library import BRANDS


def _window_alive(win):
    try:
        return bool(win.winfo_exists())
    except tk.TclError:
        return False


def _focus_window(page, attr):
    win=getattr(page,attr,None)
    if win is None:
        return None
    if not _window_alive(win):
        if getattr(page,attr,None) is win:
            delattr(page,attr)
        return None
    try:
        win.deiconify()
        win.lift()
        win.focus_set()
    except tk.TclError:
        if getattr(page,attr,None) is win:
            delattr(page,attr)
        return None
    return win


def _focus_auto_progress(page):
    state=getattr(page,"_auto_jd_progress",None)
    if not isinstance(state,dict) or state.get("done"):
        return None
    win=state.get("win")
    if win is None or not _window_alive(win):
        return None
    try:
        win.deiconify()
        win.lift()
        win.focus_set()
    except tk.TclError:
        return None
    return win


def _focus_active_session(page):
    win=_focus_window(page,"_jd_dialog")
    if win is not None:
        return win
    return _focus_auto_progress(page)


def _manual_draft(job):
    if job.get("deleted") or job.get("jd_label") == "Confirmed" or job.get("jd_preview"):
        return False
    return bool(job.get("draft") or (job.get("jd_label") == "Excerpt" and job.get("jd")))


def _preview(job):
    return bool(job.get("jd_preview")) and not job.get("deleted")


class Batch:
    def __init__(self,page,selected_ids=None,refresh=False):
        self.page=page
        self.db=page.db
        self.conn=self.db._conn
        self.last=None
        self.refresh_mode=bool(refresh)
        if selected_ids is None:
            selected_ids=page.visible_checked_ids()
        self.selected_ids=list(dict.fromkeys(selected_ids))
        with self.conn:
            self.conn.execute("CREATE TABLE IF NOT EXISTS jd_batch(singleton INTEGER PRIMARY KEY CHECK(singleton=1), ids TEXT NOT NULL)")
        row=self.conn.execute("SELECT ids FROM jd_batch WHERE singleton=1").fetchone()
        try:
            saved=json.loads(row[0]) if row else []
        except (TypeError,ValueError):
            saved=[]
        if not isinstance(saved,list):
            saved=[]
        active=[job for job in page.jobs.values() if not job.get("deleted")]
        self.ids=remaining(saved,active)
        self.update_visible()
        self.total=len(self.ids)

    def checkpoint(self,ids):
        with self.conn:
            self.conn.execute("INSERT OR REPLACE INTO jd_batch VALUES(1,?)",(json.dumps(ids),))
        self.ids=ids

    def update_visible(self):
        jobs=self.page.jobs
        self.visible=[jobs[jid] for jid in self.selected_ids
                      if jid in jobs and not jobs[jid].get("deleted")]
        return self.visible

    def linkedin_scope_allowed(self):
        source=getattr(self.page,"source",None)
        try:
            current=source.get()
        except Exception:
            current="All sources"
        return current in ("All sources",BRANDS["linkedin"])

    auto_linkedin_allowed=linkedin_scope_allowed

    def setup(self,finished=False):
        if self.refresh_mode:
            return self.setup_refresh()
        return self.setup_fill(finished)

    def setup_fill(self,finished=False):
        existing=_focus_window(self.page,"_jd_setup_window")
        if existing is not None:
            return existing
        if not finished:
            active=_focus_active_session(self.page)
            if active is not None:
                return active
        win=tk.Toplevel(self.page)
        win.title("Completed JD")
        win.transient(self.page.winfo_toplevel())
        self.page._jd_setup_window=win
        self._bind_setup_cleanup(win)
        frame=ttk.Frame(win,padding=20)
        frame.pack()
        def label(text,**options):
            w=ttk.Label(frame,text=text,wraplength=540,justify="left",**options)
            w.pack(anchor="w",pady=5)
            return w
        label("Batch complete" if finished else "Completed JD",font=("Microsoft YaHei UI",13,"bold"))
        if finished:
            label("Skipped jobs remain available for future batches.")
            if self.last:
                ttk.Button(frame,text="Undo last",command=lambda:self.undo(win)).pack(anchor="w")
            ttk.Button(frame,text="Done",command=win.destroy).pack(anchor="e")
            return win
        from jd_inbox import targets
        from jd_inbox import preview_candidates, confirm_previews
        from auto_jd import EXTENSION_VERSION, launch
        label(f"Processing only the {len(self.visible)} jobs selected at launch, including screened-out jobs. Previous queues excluded.")
        label("Fetch and confirm only unapplied LinkedIn jobs with validated text. Skip deleted jobs, confirmed descriptions, previews and drafts.")
        count=label("",foreground="#007666")
        preview=ttk.Button(frame,text="Confirm previous LinkedIn previews")
        preview.pack(anchor="w",pady=(0,4))
        def confirm_old():
            if _focus_active_session(self.page) is not None:
                return
            jobs=self.visible
            n=len(preview_candidates(jobs))
            if not n:
                refresh()
                return
            if not messagebox.askyesno(
                "Confirm previews",
                f"Selection includes {n} previous LinkedIn previews to validate and confirm.\n"
                "Only active, unapplied jobs with matching IDs, post URLs and valid text will change.\nConfirm?",
                parent=win):
                return
            done=confirm_previews(self.db,jobs)
            self.page.reload()
            self.update_visible()
            self.page.footer.config(text=f"Confirmed {len(done)} previews and updated screening")
            refresh()
        def refresh():
            self.update_visible()
            manual=[job for job in self.visible if not job.get("deleted")]
            ids=plan(manual,True)
            auto_visible=self.visible if self.auto_linkedin_allowed() else []
            n=len(targets(auto_visible,True))
            m=len(preview_candidates(self.visible))
            count.config(text=f"Selected: {len(self.visible)} · Eligible: {n} LinkedIn jobs · Previous previews: {m} · Manual queue: {len(ids)} items")
            check.configure(state="normal" if n else "disabled")
            auto.configure(state="normal" if n else "disabled")
            start.configure(state="normal" if ids else "disabled")
            start.config(text=f"New batch ({len(self.visible)})")
            preview.configure(state="normal" if m else "disabled",command=confirm_old)
        run=ttk.Frame(frame)
        run.pack(anchor="w",pady=6)
        auto=ttk.Button(run,text="Fetch automatically LinkedIn JD",command=lambda:launch(self,win,True))
        auto.pack(side="left")
        check=ttk.Button(run,text="Connect first",command=lambda:launch(self,win,True,check=True))
        check.pack(side="left",padx=8)
        label(f"In Edge, enable the extension {EXTENSION_VERSION} and sign in to LinkedIn. Keep working in another tab. If direct launch fails, choose Connect first.")
        ttk.Separator(frame).pack(fill="x",pady=6)
        label("Manual mode",foreground="#007666")
        label("Open one posting at a time. LinkedIn supports automatic receipt for 90 seconds. For SEEK and Indeed, copy manually. Review and save before continuing. Closing pauses the queue and discards unsaved previews.")
        label("A   Select the About the job heading and text, then press Ctrl+C.\nB   Click the extension to copy the current description.")
        ttk.Button(frame,text="Open extension folder",command=lambda:os.startfile(str(Path(__file__).resolve().parent/"jd_extension"))).pack(anchor="w")
        def begin(resume=False):
            if _focus_active_session(self.page) is not None:
                return
            if not resume:
                jobs=[job for job in self.visible if not job.get("deleted")]
                new_ids=plan(jobs,True)
                if not new_ids:
                    return
                if self.ids and not messagebox.askyesno(
                        "New batch",
                        f"Replace the previous queue with {len(new_ids)} selected jobs?\n"
                        f"Previous jobs remaining: {len(self.ids)}. They will not be added. Saved descriptions will stay intact.",
                        parent=win):
                    return
                self.checkpoint(new_ids)
            self.total=len(self.ids)
            win.destroy()
            self.next()
        bar=ttk.Frame(frame)
        bar.pack(fill="x",pady=(16,0))
        start=ttk.Button(bar,text="Start new batch",command=begin)
        start.pack(side="left")
        if self.ids:
            ttk.Button(bar,text=f"Resume previous queue: {len(self.ids)} (previous selection only)",command=lambda:begin(True)).pack(side="left",padx=10)
        ttk.Button(bar,text="Cancel",command=win.destroy).pack(side="right")
        if self.ids:
            label(f"Resume previous queue: {len(self.ids)} (previous selection only). This excludes the current selection of {len(self.visible)}.",foreground="#007666")
        refresh()
        return win

    def setup_refresh(self):
        existing=_focus_window(self.page,"_jd_setup_window")
        if existing is not None:
            return existing
        active=_focus_active_session(self.page)
        if active is not None:
            return active
        win=tk.Toplevel(self.page)
        win.title("Refetch JD")
        win.transient(self.page.winfo_toplevel())
        self.page._jd_setup_window=win
        self._bind_setup_cleanup(win)
        frame=ttk.Frame(win,padding=20)
        frame.pack()
        def label(text,**options):
            w=ttk.Label(frame,text=text,wraplength=540,justify="left",**options)
            w.pack(anchor="w",pady=5)
            return w
        label("Refetch JD",font=("Microsoft YaHei UI",13,"bold"))
        try:
            current_source=self.page.source.get()
        except Exception:
            current_source="All sources"
        label(f"Selected at launch: {len(self.visible)} jobs (filter: {current_source}; previous queue excluded). Only active, unapplied LinkedIn jobs with IDs are eligible. SEEK and Indeed are excluded.")
        label("New text replaces confirmed descriptions, drafts and previews. Failed fetches keep existing text. Expired LinkedIn jobs are archived.")
        scope_ok=self.linkedin_scope_allowed()
        if not scope_ok:
            label("Select LinkedIn or All sources to enable refetch.",foreground="#b3261e")
        from jd_inbox import refresh_targets
        from auto_jd import EXTENSION_VERSION, launch
        def collect():
            self.update_visible()
            jobs=[job for job in self.visible if not job.get("deleted")]
            by_id={job["job_id"]:job for job in jobs}
            items=[]
            seen=set()
            if scope_ok:
                for entry in refresh_targets(jobs):
                    if not isinstance(entry,(tuple,list)) or len(entry)<2:
                        continue
                    jid,sid=entry[0],entry[1]
                    if jid in by_id and jid not in seen:
                        seen.add(jid)
                        items.append((jid,sid))
            confirmed=sum(1 for jid,_ in items if by_id[jid].get("jd_label")=="Confirmed")
            drafts=sum(1 for jid,_ in items if _manual_draft(by_id[jid]))
            previews=sum(1 for jid,_ in items if _preview(by_id[jid]))
            skipped=len(jobs)-len(items)
            return jobs,items,confirmed,drafts,previews,skipped
        jobs,items,confirmed,drafts,previews,skipped=collect()
        label(f"Eligible: {len(items)} · Replace confirmed: {confirmed} / drafts: {drafts} / previews: {previews} · Skip: {skipped} items",foreground="#007666")
        if not items:
            label("No selected LinkedIn jobs are eligible.")
        run=ttk.Frame(frame)
        run.pack(anchor="w",pady=(10,0))
        def start(check):
            if _focus_active_session(self.page) is not None:
                return
            jobs,items,confirmed,drafts,previews,skipped=collect()
            if not scope_ok or not items:
                return
            prompt=(
                "Confirm description refresh: \n"
                f"Only the selected {len(items)} LinkedIn jobs. No SEEK, Indeed or previous queue entries.\n"
                f"Replace confirmed descriptions: {confirmed}, drafts: {drafts}, previews: {previews}. Skip: {skipped}.\n"
                "Failed fetches keep existing text. Expired jobs will be archived.\nStart now?")
            if not messagebox.askyesno("Confirm refetch JD",prompt,parent=win):
                return
            launch(self,win,True,check=check,refresh=True)
        direct=ttk.Button(run,text="Start directly",command=lambda:start(False))
        direct.pack(side="left")
        connect=ttk.Button(run,text="Connect first",command=lambda:start(True))
        connect.pack(side="left",padx=8)
        if not items or not scope_ok:
            direct.config(state="disabled")
            connect.config(state="disabled")
        label(f"In Edge, enable the extension {EXTENSION_VERSION} and sign in to LinkedIn. Connect first checks the extension before starting.")
        ttk.Button(frame,text="Cancel",command=win.destroy).pack(anchor="e",pady=(14,0))
        return win

    def _bind_setup_cleanup(self,win):
        def on_destroy(event):
            if event.widget is win and getattr(self.page,"_jd_setup_window",None) is win:
                delattr(self.page,"_jd_setup_window")
        win.bind("<Destroy>",on_destroy,add="+")

    def next(self):
        while self.ids:
            try: job=self.db.detail(self.ids[0])
            except KeyError: job=None
            if job and not job.get("deleted") and remaining([self.ids[0]],[job]): break
            self.checkpoint(self.ids[1:])
        if not self.ids:
            return self.setup(True)
        win=DescriptionDialog(self.page,job,self)
        sid=next((s["source_id"] for s in job["sources"] if s["source"]=="linkedin"
                  and s["source_id"].isascii() and s["source_id"].isdigit()),None)
        if sid and self.auto_linkedin_allowed() and not win.candidate:
            win.schedule_auto_receive(sid)

    def snapshot(self,jid):
        return tuple(tuple(row) if row else None for row in (
            self.conn.execute("SELECT changes FROM edits WHERE job_id=?",(jid,)).fetchone(),
            self.conn.execute("SELECT page,preview,fetched FROM jd_pages WHERE job_id=?",(jid,)).fetchone()))

    def advance(self,win,before=None):
        jid=self.ids[0]
        self.last=(jid,before,self.snapshot(jid) if before else None)
        self.checkpoint(self.ids[1:])
        win.destroy()
        self.next()

    def undo(self,win):
        jid,before,after=self.last
        if not messagebox.askyesno("Undo last","Undo the last save or skip and return to that job? The unsaved preview will be lost.",parent=win):
            return
        try:
            with self.conn:
                self.conn.execute("BEGIN IMMEDIATE")
                if before:
                    if self.snapshot(jid)!=after:
                        raise ValueError("The previous item changed. Cannot undo.")
                    self.conn.execute("UPDATE edits SET changes=? WHERE job_id=?",(before[0] or ("{}",))+(jid,))
                    self.conn.execute("DELETE FROM jd_pages WHERE job_id=?",(jid,))
                    if before[1]:
                        self.conn.execute("INSERT INTO jd_pages(job_id,page,preview,fetched) VALUES(?,?,?,?)",(jid,*before[1]))
                ids=[jid,*self.ids]
                self.conn.execute("INSERT OR REPLACE INTO jd_batch VALUES(1,?)",(json.dumps(ids),))
        except (ValueError,sqlite3.Error) as exc:
            return messagebox.showerror("Undo failed",str(exc),parent=win)
        self.ids=ids
        self.last=None
        win.destroy()
        self.page.reload(jid)
        self.next()
