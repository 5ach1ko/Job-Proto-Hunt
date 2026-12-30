"""Local comparison window and a separate, opt-in DeepSeek preview."""
from pathlib import Path
import queue
import tempfile
import threading
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from tkinter.scrolledtext import ScrolledText

from core import ApiError
import job_fit
import resume_draft
from job_fit import apply_choices, ordered, eligible, resume_text, rank, report, review_inputs, analyse
from application_ui import ApplicationWindow, DEFAULT_MODEL, MODEL_CHOICES
import preferences
from job_sort import SortState, job_date, local_date, sort_datetime, sort_number, sort_text
from material_paths import MATERIAL_NONE, MATERIAL_STATUSES
from material_inputs import (
    KIND_COVER,
    KIND_RESUME,
    KINDS,
    PROTOTYPE_PREFS,
    RULES_PREFS,
    MaterialInputs,
)

try:
    import codex_provider
except ImportError:
    codex_provider = None


RESUME_PREF = "resume_path"
GENERATION_PREF = "material_generation_calls"
GENERATION_MODES = ("One call", "Two calls (extract terms first)")


def replace(box,text):
    box.configure(state="normal")
    box.delete("1.0","end")
    box.insert("1.0",text)
    box.configure(state="disabled")


class FitWindow(tk.Toplevel):
    SORT_DEFAULTS={"Overall":True,"Coverage":True,"Job title":False,"Company":False,"Added":True,"Resume":False}
    _codex_checking=False
    _material_refresh_after_id=None

    def __init__(self,page):
        super().__init__(page)
        self.page=page
        self._preview=None
        self._analysis_window=None
        self.jobs=[page.jobs[jid] for jid in page.tree.get_children()]
        self.resume=""
        self.resume_path=None
        self.cover=""
        self.cover_path=None
        self._cover_loaded_path=None
        self._resume_matched=False
        self.kind=KIND_RESUME
        self._remembered_resume=preferences.get(RESUME_PREF,"").strip()
        self.rows={}
        self.ai={}
        self.choices={}
        self.checked=set()
        self._material_labels={}
        self._material_refresh_after_id=None
        self._codex_checking=False
        self._wrap_labels=[]
        self.sort_state=SortState(self.SORT_DEFAULTS)
        self.title("Generate")
        width=max(480,min(1120,self.winfo_screenwidth()-40))
        height=max(360,min(740,self.winfo_screenheight()-80))
        self.geometry(f"{width}x{height}")
        self.minsize(min(480,width),min(340,height))
        self.transient(page.winfo_toplevel())
        self.protocol("WM_DELETE_WINDOW",self.close)
        main=ttk.Frame(self,padding=10)
        main.pack(fill="both",expand=True)
        n=sum(eligible(j) for j in self.jobs)
        pending=sum(j["jd_label"]=="Pending" and j["stage"]=="Not applied" for j in self.jobs)
        self.model_var=tk.StringVar(value=DEFAULT_MODEL)
        self.cover_model_var=tk.StringVar(value=self.model_var.get())
        self._cover_model_explicit=False
        self._syncing_cover_model=False
        self.model_var.trace_add("write",self._on_resume_model_changed)
        self.cover_model_var.trace_add("write",self._on_cover_model_changed)
        top=ttk.Frame(main)
        top.pack(fill="x",pady=(0,4))
        ttk.Label(top,text="Resume model").pack(side="left")
        self.model_combo=ttk.Combobox(
            top,
            textvariable=self.model_var,
            values=MODEL_CHOICES,
            state="readonly",
            width=12,
        )
        self.model_combo.pack(side="left",padx=(6,0))
        ttk.Label(top,text="Letter model").pack(side="left",padx=(8,0))
        self.cover_model_combo=ttk.Combobox(
            top,
            textvariable=self.cover_model_var,
            values=MODEL_CHOICES,
            state="readonly",
            width=12,
        )
        self.cover_model_combo.pack(side="left",padx=(6,0))
        self.cover_model_combo.bind("<<ComboboxSelected>>",self._on_cover_model_selected)
        self.codex_check_button=ttk.Button(
            top,text="Check Codex",command=self.check_codex_login
        )
        self.codex_check_button.pack(side="left",padx=(8,0))
        self.minimize_button=ttk.Button(
            top,text="Minimize",command=lambda:self._root().iconify()
        )
        self.minimize_button.pack(side="right",padx=(8,0))
        self.codex_status=ttk.Label(top,text="",foreground="#143247")
        self.codex_status.pack(side="left",padx=(8,0),fill="x",expand=True)
        self._wrap_labels=[(self.codex_status,360)]
        self.inputs=MaterialInputs(
            main,
            on_activate=self._on_kind_activated,
            on_prototype=self._pick_prototype,
            on_rules=self.choose_rules,
            on_use_last=self.use_last_resume,
            on_toggle=self._on_kind_toggled,
        )
        self.inputs.pack(fill="x",pady=(0,4))
        self.use_last=self.inputs.use_last_button
        saved_cover=self.inputs.path(KIND_COVER)
        if saved_cover:
            try:
                self.cover_path=Path(saved_cover).expanduser()
            except (OSError,RuntimeError,ValueError):
                self.cover_path=None
        generate=ttk.Frame(main)
        generate.pack(fill="x",pady=(0,4))
        self.application=ttk.Button(generate,text="Generate highlighted",command=self.open_application,state="disabled")
        self.application.pack(side="left")
        self.batch=ttk.Button(generate,text="Generate selected",command=self.open_batch,state="disabled")
        self.batch.pack(side="left",padx=(6,0))
        self.generation_mode=ttk.Combobox(
            generate,values=GENERATION_MODES,state="readonly",width=24,
        )
        self.generation_mode.current(1 if preferences.get(GENERATION_PREF)=="2" else 0)
        self.generation_mode.pack(side="left",padx=(8,0))
        self.generation_mode.bind(
            "<<ComboboxSelected>>",
            lambda _event:preferences.set_value(GENERATION_PREF,str(self.generation_mode.current()+1)),
        )
        footer=ttk.Frame(main)
        footer.pack(side="bottom",fill="x",pady=(6,0))
        footer_row=ttk.Frame(footer)
        footer_row.pack(fill="x")
        self.locate=ttk.Button(footer_row,text="Find in library",command=self.open_job,state="disabled")
        self.locate.pack(side="left")
        self.full=ttk.Button(footer_row,text="View full JD",command=self.full_jd,state="disabled")
        self.full.pack(side="left",padx=(4,0))
        self.correct=ttk.Button(footer_row,text="Review skills",command=self.verify,state="disabled")
        self.correct.pack(side="left",padx=(4,0))
        self.inspect=ttk.Button(footer_row,text="View parsed resume",command=self.inspect_text,state="disabled")
        self.inspect.pack(side="left",padx=(4,0))
        self.review=ttk.Button(footer_row,text="DeepSeek Preview duty analysis",command=self.preview,state="disabled")
        self.review.pack(side="right")
        status_row=ttk.Frame(footer)
        status_row.pack(fill="x",pady=(4,0))
        self.status=ttk.Label(status_row,foreground="#007666")
        self.status.pack(side="left",fill="x",expand=True)
        ttk.Button(status_row,text="Close",command=self.close).pack(side="right",padx=(6,0))
        self.status.configure(text=f"Filtered: {len(self.jobs)} · Eligible: {n} · Pending: {pending} records")
        split=ttk.Panedwindow(main,orient="horizontal")
        split.pack(fill="both",expand=True)
        left=ttk.Frame(split,width=420)
        split.add(left,weight=1)
        checks=ttk.Frame(left)
        checks.pack(fill="x",pady=(0,4))
        self.select_all_button=ttk.Button(checks,text="Select all",command=self.select_all_visible)
        self.select_all_button.pack(side="left")
        self.clear_button=ttk.Button(checks,text="Clear",command=self.clear_checks,state="disabled")
        self.clear_button.pack(side="left",padx=(6,0))
        self.checked_label=ttk.Label(checks,text="Selected 0 / Shown 0")
        self.checked_label.pack(side="left",padx=(10,0))
        self.material_filter=ttk.Combobox(checks,state="readonly",
                                          values=("All documents",*MATERIAL_STATUSES),width=10)
        self.material_filter.current(0)
        self.material_filter.pack(side="left",padx=(10,0))
        self.material_filter.bind("<<ComboboxSelected>>",self.filter)
        fields=("Pick","Priority","Overall","Coverage","Job title","Company","Added","Resume")
        self.table=ttk.Treeview(left,columns=fields,show="headings",selectmode="extended",style="Jobs.Treeview")
        for field,width in zip(fields,(34,78,70,70,148,116,116,96)):
            options={"text":"Documents" if field=="Resume" else field}
            if field in self.SORT_DEFAULTS:
                options["command"]=lambda column=field:self.sort_by(column)
            self.table.heading(field,**options)
            self.table.column(field,width=width,
                minwidth=32 if field=="Pick" else (78 if field=="Added" else (96 if field=="Resume" else 55)),
                stretch=field in ("Job title","Company"))
        self.table.heading("Pick",text="Pick",command=self.toggle_all_visible)
        self.xscroll=ttk.Scrollbar(left,orient="horizontal",command=self.table.xview)
        self.xscroll.pack(side="bottom",fill="x")
        self.yscroll=ttk.Scrollbar(left,orient="vertical",command=self.table.yview)
        self.yscroll.pack(side="right",fill="y")
        self.table.configure(xscrollcommand=self.xscroll.set,yscrollcommand=self.yscroll.set)
        self.table.pack(fill="both",expand=True)
        self.table.tag_configure("top",foreground="#006957",background="#e9f6f3")
        self.table.bind("<<TreeviewSelect>>",self.show)
        self.table.bind("<Button-1>",self._on_tree_click)
        self.table.bind("<space>",self._on_space)
        self.box=ScrolledText(split,width=36,height=12,font=("Segoe UI",10),wrap="word",padx=12,pady=10,spacing3=5)
        split.add(self.box,weight=1)
        replace(self.box,"Load and match a resume to see scores. Matching is optional. Choose a document type and generate for one or more jobs.\n\nTemplates and rules apply here. Review and edit the text before any optional DeepSeek analysis." if n else
                "No eligible jobs. Confirm full descriptions in the library or reset filters.")
        for event_name in ("<FocusIn>","<Map>","<Visibility>"):
            self.bind(event_name,self._on_window_event,add="+")
        self.bind("<Configure>",self._on_resize,add="+")
        self._update_kind_ui()
        self._refresh_use_last_state()
        self._init_rows()

    def _on_resize(self,event):
        if event.widget is not self:
            return
        width=max(260,event.width)
        for label,pad in self._wrap_labels:
            label.configure(wraplength=max(180,width-pad))

    def check_codex_login(self):
        if self._codex_checking:
            return
        self._codex_checking=True
        self.codex_check_button.configure(state="disabled")
        self.codex_status.configure(text="Checking Codex sign-in…",foreground="#143247")
        results=queue.Queue()

        def work():
            module=codex_provider
            if module is None:
                results.put((False,"Cannot load Codex. Check installation."))
                return
            try:
                codex_path=module._find_codex()
                env=module._safe_env()
                with tempfile.TemporaryDirectory(prefix="codex-login-check-") as directory:
                    module._require_chatgpt_login(codex_path,Path(directory),env)
            except ImportError:
                results.put((False,"Cannot load Codex. Check installation."))
            except ApiError as exc:
                results.put((False,str(exc) or "Codex Sign-in check failed."))
            except Exception:
                results.put((False,"Codex Check Codex installation and ChatGPT sign-in."))
            else:
                results.put((True,"Codex Signed in to ChatGPT. Generation requires confirmation."))

        threading.Thread(target=work,daemon=True).start()
        self.after(80,lambda:self._poll_codex_login(results))

    def _poll_codex_login(self,results):
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return
        try:
            ok,message=results.get_nowait()
        except queue.Empty:
            self.after(100,lambda:self._poll_codex_login(results))
            return
        self._codex_checking=False
        self.codex_check_button.configure(state="normal")
        self.codex_status.configure(
            text=message,
            foreground="#007666" if ok else "#b00020",
        )

    def _placeholder_row(self,job):
        return {
            "job":job,
            "priority":"Unscored",
            "level":4,
            "total":0,
            "score":None,
            "fit":None,
            "base":{"matched":[],"missing":[],"ignored":[]},
            "matched":[],
            "missing":[],
            "ignored":[],
            "groups":{},
            "active_weight":0,
            "placeholder":True,
        }

    def _init_rows(self):
        self.rows={
            job["job_id"]:self._placeholder_row(job)
            for job in self.jobs
            if eligible(job)
        }
        self.checked.intersection_update(self.rows)
        self._resume_matched=False
        self._render_rows()

    def _pick_prototype(self,kind):
        if kind==KIND_COVER:
            self.pick_cover()
        elif kind==KIND_RESUME:
            self.pick()

    def set_kind(self,kind):
        if kind not in KINDS:
            return
        self.inputs.activate(kind)

    def _on_kind_activated(self,kind):
        if kind not in KINDS:
            return
        self.kind=kind
        self._update_kind_ui()
        self.show()

    def _on_kind_toggled(self,kind=None):
        self._update_kind_ui()
        self.update_application_state()

    def _enabled_kinds(self):
        return [kind for kind in KINDS if self.inputs.enabled[kind].get()]

    def _update_kind_ui(self):
        labels={KIND_RESUME:"Resume",KIND_COVER:"Cover letter"}
        kinds=self._enabled_kinds()
        summary="+".join(labels[kind] for kind in kinds) if kinds else "No documents selected"
        self.application.configure(text=f"Generate highlighted ({summary})")
        self.batch.configure(text=f"Generate selected ({summary})")

    def _saved_resume_path(self):
        saved=preferences.get(RESUME_PREF,"").strip()
        if saved:
            self._remembered_resume=saved
        return saved or self._remembered_resume

    def _refresh_use_last_state(self):
        self.use_last.configure(state="normal" if self._saved_resume_path() else "disabled")

    def _absolute_resume_path(self,path):
        resolved=Path(path).expanduser()
        if not resolved.is_absolute():
            try:
                resolved=resolved.resolve()
            except (OSError,RuntimeError,ValueError):
                resolved=resolved.absolute()
        return resolved

    def _load_resume(self,path,remember=False):
        path=self._absolute_resume_path(path)
        try:
            text=resume_text(str(path))
            rows=rank(self.jobs,text)
        except (ValueError,OSError) as exc:
            return messagebox.showerror("Cannot compare",str(exc),parent=self)
        changed=self.resume_path!=path or self.resume!=text
        if changed and self._resume_matched:
            self.checked.clear()
        self.resume=text
        self.resume_path=path
        self._resume_matched=True
        self.ai.clear()
        self.choices.clear()
        self.filename=path.name[:35]
        if remember:
            preferences.set_value(RESUME_PREF,str(path))
            self._remembered_resume=str(path)
        self._refresh_use_last_state()
        self.populate(rows)
        self.inputs.set_path(KIND_RESUME,str(path),remember=False)
        return True

    def _initial_dialog_options(self,pref_name,saved=None):
        options={}
        if saved is None:
            saved=preferences.get(pref_name,"")
        saved=saved.strip()
        if not saved:
            return options
        try:
            saved_path=Path(saved).expanduser()
        except (OSError,RuntimeError,ValueError):
            return options
        options["initialfile"]=saved_path.name
        initial=preferences.initial_dir(pref_name)
        if not initial:
            try:
                if saved_path.parent.is_dir():
                    initial=str(saved_path.parent)
            except (OSError,RuntimeError,ValueError):
                initial=""
        if initial:
            options["initialdir"]=initial
        return options

    def pick(self):
        self.set_kind(KIND_RESUME)
        options=dict(parent=self,title="Select resume template",filetypes=[("Resume template DOCX","*.docx"),("Text resume","*.txt")])
        options.update(self._initial_dialog_options(RESUME_PREF,self._saved_resume_path()))
        path=filedialog.askopenfilename(**options)
        if not path: return
        self._load_resume(path,remember=True)

    def pick_cover(self):
        self.set_kind(KIND_COVER)
        options=dict(parent=self,title="Select cover letter template",filetypes=[("Cover letter template DOCX","*.docx")])
        options.update(self._initial_dialog_options(PROTOTYPE_PREFS[KIND_COVER]))
        path=filedialog.askopenfilename(**options)
        if not path: return
        self._load_cover(path,remember=True)

    def _load_cover(self,path,remember=False):
        path=self._absolute_resume_path(path)
        if path.suffix.lower()!=".docx":
            return messagebox.showwarning("Cannot select cover letter template","Choose a DOCX cover letter.",parent=self)
        try:
            text=resume_text(str(path))
        except (ValueError,OSError) as exc:
            return messagebox.showerror("Cannot read cover letter",str(exc),parent=self)
        self.cover=text
        self.cover_path=path
        self._cover_loaded_path=path
        self.inputs.set_path(KIND_COVER,str(path),remember=remember)
        self.update_application_state()
        return True

    def choose_rules(self,kind=KIND_RESUME):
        if kind not in KINDS:
            return
        self.set_kind(kind)
        label="Resume" if kind==KIND_RESUME else "Cover letter"
        pref=RULES_PREFS[kind]
        options=dict(
            parent=self,
            title=f"Choose {label} rules (DOCX/TXT/MD)",
            filetypes=[("Writing rules DOCX","*.docx"),("Text rules TXT/MD","*.txt *.md"),("All files","*.*")],
        )
        options.update(self._initial_dialog_options(pref))
        path=filedialog.askopenfilename(**options)
        if not path:
            return
        try:
            chosen=Path(path).expanduser()
            if chosen.suffix.lower() not in (".docx",".md",".txt"):
                messagebox.showwarning("Rules format","Select DOCX, TXT or MD rules.",parent=self)
                return
        except (OSError,RuntimeError,ValueError) as exc:
            return messagebox.showerror("Cannot select rules",str(exc),parent=self)
        self.inputs.set_rules(kind,str(chosen),remember=True)
        self.update_application_state()

    def choose_resume_rules(self):
        return self.choose_rules(KIND_RESUME)

    def choose_cover_rules(self):
        return self.choose_rules(KIND_COVER)

    pick_rules=choose_rules

    def use_last_resume(self):
        self.set_kind(KIND_RESUME)
        saved=self._saved_resume_path()
        if not saved:
            return messagebox.showerror("Cannot compare","No previous resume. Choose a DOCX or TXT file.",parent=self)
        try:
            path=Path(saved).expanduser()
            exists=path.is_file()
        except (OSError,RuntimeError,ValueError):
            exists=False
        if not exists:
            return messagebox.showerror("Cannot compare","Previous resume missing. Select another.",parent=self)
        self._load_resume(path,remember=False)

    def populate(self,rows,selected=None):
        self.inspect.configure(state="normal" if self.resume.strip() else "disabled")
        self.rows={r["job"]["job_id"]:r for r in rows}
        self.checked.intersection_update(self.rows)
        self.status.config(text=f"{self.filename}   ·   Matched {len(rows)} · Review first: {sum(r['level']==0 for r in rows)} records")
        self._render_rows(selected=selected)

    def _update_sort_headings(self):
        for field in self.SORT_DEFAULTS:
            display="Documents" if field=="Resume" else field
            self.table.heading(field,text=display+self.sort_state.arrow(field))

    def _material_label(self,job):
        return self.page._material_label(job)

    def _filtered_rows(self,materials=None):
        value=self.material_filter.get()
        rows=list(self.rows.values())
        if value not in MATERIAL_STATUSES:
            return rows
        if materials is None:
            materials={r["job"]["job_id"]:self._material_label(r["job"]) for r in rows}
        return [r for r in rows if materials.get(r["job"]["job_id"])==value]

    def _ordered_rows(self,rows=None,materials=None):
        rows=list(self.rows.values()) if rows is None else list(rows)
        column=self.sort_state.column
        if not column:
            return rows
        descending=self.sort_state.descending
        if column=="Overall":
            return sort_number(rows,lambda r:r.get("fit"),descending)
        if column=="Coverage":
            return sort_number(rows,lambda r:r.get("score"),descending)
        if column=="Job title":
            return sort_text(rows,lambda r:r["job"].get("title"),descending)
        if column=="Company":
            return sort_text(rows,lambda r:r["job"].get("company"),descending)
        if column=="Added":
            return sort_datetime(rows,lambda r:job_date(r["job"]),descending)
        if column=="Resume":
            if materials is None:
                materials={r["job"]["job_id"]:self._material_label(r["job"]) for r in rows}
            return sort_number(rows,lambda r:MATERIAL_STATUSES.index(
                materials.get(r["job"]["job_id"],MATERIAL_NONE)),descending)
        return rows

    def _render_rows(self,selected=None,keep_selection=None,focus=None,materials=None):
        self.table.delete(*self.table.get_children())
        if materials is None:
            materials={jid:self._material_label(r["job"]) for jid,r in self.rows.items()}
        self._material_labels=materials
        displayed=self._ordered_rows(self._filtered_rows(materials),materials)
        displayed_ids=[r["job"]["job_id"] for r in displayed]
        visible=set(displayed_ids)
        self.checked.intersection_update(visible)
        for r in displayed:
            jid=r["job"]["job_id"]
            j=r["job"]
            pct="—" if r["score"] is None else str(r["score"])+"%"
            fit="—" if r["fit"] is None else str(r["fit"])
            mark="☑" if jid in self.checked else "☐"
            self.table.insert("","end",iid=jid,values=(mark,r["priority"],fit,pct,j["title"],j["company"],
                              local_date(job_date(j)) or "—",materials.get(jid,MATERIAL_NONE)),
                              tags=("top",) if r["level"]==0 else ())
        if displayed:
            valid=[jid for jid in (keep_selection or ()) if jid in visible]
            if valid:
                target=selected if selected in valid else valid[0]
            else:
                target=selected if selected in visible else displayed_ids[0]
                valid=[target]
            self.table.selection_set(valid[0])
            for jid in valid[1:]:
                self.table.selection_add(jid)
            self.table.focus(focus if focus in valid else target)
            self.table.see(target)
            self.show()
        else:
            self.locate.config(state="disabled")
            self.full.config(state="disabled")
            self.correct.config(state="disabled")
            self.review.config(state="disabled")
            replace(self.box,"No jobs match the filters." if self.rows else
                    "No eligible jobs. Confirm full descriptions in the library or reset filters.")
            self._refresh_inspect_state()
        self._update_check_controls()

    def filter(self,*_):
        selection=self.table.selection()
        focus=self.table.focus()
        selected=focus if focus in selection else (selection[0] if selection else None)
        self._render_rows(selected=selected,keep_selection=selection,focus=focus)

    def _on_window_event(self,event):
        if event.widget is not self:
            return
        self._schedule_material_refresh()

    def _schedule_material_refresh(self):
        if self._material_refresh_after_id is not None:
            return
        try:
            if not self.winfo_exists():
                return
            self._material_refresh_after_id=self.after_idle(self._flush_material_refresh)
        except tk.TclError:
            self._material_refresh_after_id=None

    def _flush_material_refresh(self):
        self._material_refresh_after_id=None
        self.refresh_materials()

    def _on_window_foreground(self):
        self.refresh_materials()

    def refresh_materials(self):
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return
        if getattr(self.page,"_material_batch_depth",0):
            return
        if not self.rows:
            return
        materials={jid:self._material_label(r["job"]) for jid,r in self.rows.items()}
        if materials==self._material_labels:
            return
        selection=self.table.selection()
        focus=self.table.focus()
        selected=focus if focus in selection else (selection[0] if selection else None)
        self._render_rows(selected=selected,keep_selection=selection,focus=focus,materials=materials)

    def sort_by(self,column):
        if column not in self.SORT_DEFAULTS:
            return
        self.sort_state.click(column)
        self._update_sort_headings()
        selection=self.table.selection()
        focus=self.table.focus()
        selected=focus if focus in selection else (selection[0] if selection else None)
        self._render_rows(selected=selected,keep_selection=selection,focus=focus)
        self.table.yview_moveto(0)

    def _visible_jids(self):
        return [jid for jid in self.table.get_children() if jid in self.rows]

    def _on_tree_click(self,event):
        if self.table.identify_region(event.x,event.y)!="cell":
            return None
        if self.table.identify_column(event.x)!="#1":
            return None
        jid=self.table.identify_row(event.y)
        if jid:
            self.toggle_check(jid)
        return "break"

    on_tree_click=_on_tree_click

    def _on_space(self,event=None):
        selected=self.table.selection()
        focus=self.table.focus()
        if len(selected)==1:
            jid=selected[0]
        elif focus in self.rows:
            jid=focus
        elif selected:
            jid=selected[0]
        else:
            jid=None
        if jid:
            self.toggle_check(jid)
        return "break"

    def toggle_check(self,jid):
        if jid not in self.rows or not self.table.exists(jid):
            return
        if jid in self.checked:
            self.checked.remove(jid)
        else:
            self.checked.add(jid)
        self._refresh_checks((jid,))

    def select_all_visible(self):
        visible=self._visible_jids()
        rows=[jid for jid in visible if jid not in self.checked]
        self.checked.update(visible)
        self._refresh_checks(rows)

    select_all=select_all_visible

    def toggle_all_visible(self):
        visible=self._visible_jids()
        if not (visible and all(jid in self.checked for jid in visible)):
            self.select_all_visible()
            return
        self.checked.difference_update(visible)
        self._refresh_checks(visible)

    def clear_checks(self):
        rows=[jid for jid in self._visible_jids() if jid in self.checked]
        self.checked.clear()
        self._refresh_checks(rows)

    clear_selection=clear_checks

    def visible_checked_ids(self):
        return [jid for jid in self._visible_jids() if jid in self.checked]

    visible_checked=visible_checked_ids
    checked_ids=visible_checked_ids

    def select_materials_retry(self,jids):
        """Replace checks with the visible subset of supplied retry ids."""
        if isinstance(jids,str):
            candidates=[jids]
        else:
            try:
                candidates=list(jids or ())
            except TypeError:
                candidates=[]
        visible_ids=self._visible_jids()
        visible=set(visible_ids)
        wanted=set()
        for jid in candidates:
            try:
                valid=jid in visible
            except TypeError:
                valid=False
            if valid and jid not in wanted:
                wanted.add(jid)
        rows=[jid for jid in visible_ids if (jid in wanted)!=(jid in self.checked)]
        self.checked=wanted
        self._refresh_checks(rows)
        return self.visible_checked_ids()

    def _refresh_checks(self,rows=None):
        for jid in (self.table.get_children() if rows is None else rows):
            if jid in self.rows:
                self.table.set(jid,"Pick","☑" if jid in self.checked else "☐")
        self._update_check_controls()

    def _update_check_controls(self):
        visible=self._visible_jids()
        checked_count=sum(1 for jid in visible if jid in self.checked)
        self.checked_label.config(text=f"Selected {checked_count} / Shown {len(visible)}")
        self.select_all_button.config(state="normal" if visible else "disabled")
        self.clear_button.config(state="normal" if checked_count else "disabled")
        self.update_application_state()

    def _refresh_inspect_state(self):
        state="normal" if self.resume.strip() and self.resume_path is not None else "disabled"
        self.inspect.configure(state=state)

    def show(self,*args):
        if not self.table.selection():
            self._refresh_inspect_state()
            self.update_application_state()
            return
        selected=self.table.selection()
        focus=self.table.focus()
        jid=focus if focus in selected and focus in self.rows else selected[0]
        row=self.rows.get(jid)
        if row is None:
            self.update_application_state()
            return
        if row.get("placeholder"):
            job=row["job"]
            location=str(job.get("location") or "").strip()
            company=str(job.get("company") or "").strip()
            subtitle=company+("  ·  "+location if location else "")
            lines=[
                str(job.get("title") or ""),
                subtitle,
                "",
                "Unscored. Match a resume to view coverage, overall score and duty analysis.",
                "No matching needed for generation. Select documents, templates and rules above.",
            ]
            replace(self.box,"\n".join(lines))
            self.locate.config(state="normal")
            self.full.config(state="normal")
            self.correct.config(state="disabled")
            self.review.config(state="disabled")
            self._refresh_inspect_state()
            self.update_application_state()
            return
        replace(self.box,(self.ai[jid]+"\n\n" if jid in self.ai else "")+report(row))
        self.locate.config(state="normal")
        self.full.config(state="normal")
        base=row.get("base") or {}
        self.correct.config(state="normal" if base.get("matched") or base.get("missing") else "disabled")
        self.review.config(state="normal" if self.resume.strip() else "disabled")
        self._refresh_inspect_state()
        self.update_application_state()

    def update_application_state(self):
        selected=self.table.selection()
        checked_ids=self.visible_checked_ids()
        batch_rows=[self.rows[jid] for jid in checked_ids if jid in self.rows]
        jobs_ready=all(
            row["job"].get("jd_label")=="Confirmed"
            and row["job"].get("stage")=="Not applied"
            and str(row["job"].get("jd") or "").strip()
            for row in batch_rows
        )
        single_ready=len(selected)==1 and selected[0] in self.rows
        batch_ready=(
            len(checked_ids)>=1
            and len(batch_rows)==len(checked_ids)
            and jobs_ready
        )
        self.application.configure(state="normal" if single_ready else "disabled")
        self.batch.configure(state="normal" if batch_ready else "disabled")

    def _selected_model(self):
        value=self.model_var.get()
        return value if value in MODEL_CHOICES else DEFAULT_MODEL

    def _selected_cover_model(self):
        value=self.cover_model_var.get()
        return value if value in MODEL_CHOICES else DEFAULT_MODEL

    def _on_resume_model_changed(self,*_):
        if self._cover_model_explicit:
            return
        value=self.model_var.get()
        if self.cover_model_var.get()==value:
            return
        self._syncing_cover_model=True
        try:
            self.cover_model_var.set(value)
        finally:
            self._syncing_cover_model=False

    def _on_cover_model_changed(self,*_):
        if self._syncing_cover_model:
            return
        self._cover_model_explicit=True

    def _on_cover_model_selected(self,*_):
        self._cover_model_explicit=True

    def _selected_jobs_for(self,batch):
        if batch:
            jids=self.visible_checked_ids()
            if not jids:
                messagebox.showwarning("No jobs checked","Check jobs in the table before batch generation.",parent=self)
                return None
        else:
            selected=self.table.selection()
            if len(selected)!=1:
                messagebox.showwarning("No highlighted job","Highlight a job in the table.",parent=self)
                return None
            jids=[selected[0]]
        rows=[]
        for jid in jids:
            row=self.rows.get(jid)
            if row is None:
                messagebox.showwarning("Job unavailable","Selected job is no longer eligible.",parent=self)
                return None
            rows.append(row)
        return list(jids),[row["job"] for row in rows]

    def _prototype_raw(self,kind):
        raw=self.inputs.path(kind)
        if not raw:
            path=self.resume_path if kind==KIND_RESUME else self.cover_path
            raw=str(path) if path is not None else ""
        return str(raw).strip()

    def _validate_material(self,kind):
        label="Resume" if kind==KIND_RESUME else "Cover letter"
        reasons=[]
        proto=None
        text=""
        raw=self._prototype_raw(kind)
        if not raw:
            reasons.append(f"Not selected {label} Template DOCX")
        else:
            try:
                candidate=Path(raw).expanduser()
            except (OSError,RuntimeError,ValueError):
                reasons.append(f"{label} Invalid template path")
            else:
                if candidate.suffix.lower()!=".docx":
                    reasons.append(f"{label} Template must be DOCX")
                else:
                    try:
                        value=job_fit.resume_text(str(candidate))
                    except (ValueError,OSError) as exc:
                        message=str(exc).strip()
                        reasons.append(f"{label} Cannot read template"+(f": {message}" if message else ""))
                    else:
                        if not isinstance(value,str) or not value.strip():
                            reasons.append(f"{label} Empty template")
                        else:
                            proto=candidate
                            text=value
        rules=None
        raw_rules=self.inputs.rules_path(kind) or ""
        if not raw_rules:
            reasons.append(f"Not selected {label} Writing rules")
        else:
            try:
                candidate=Path(str(raw_rules).strip()).expanduser()
            except (OSError,RuntimeError,ValueError):
                reasons.append(f"{label} Invalid rules path")
            else:
                try:
                    rules_text=resume_draft._load_rules(candidate)
                except Exception as exc:
                    message=str(exc).strip()
                    reasons.append(f"{label} Cannot read rules"+(f": {message}" if message else ""))
                else:
                    if not isinstance(rules_text,str) or not rules_text.strip():
                        reasons.append(f"{label} Empty or invalid rules")
                    else:
                        rules=candidate
        if proto is None or rules is None:
            return None,reasons
        return (proto,text,rules),[]

    def _same_file(self,left,right):
        if left is None or right is None:
            return False
        try:
            if left.resolve()==right.resolve():
                return True
        except (OSError,RuntimeError,ValueError):
            pass
        try:
            return left.absolute()==right.absolute()
        except (OSError,RuntimeError,ValueError):
            return left==right

    def _preflight(self,jids,jobs):
        if not jids or not jobs or len(jids)!=len(jobs):
            return None
        enabled=self._enabled_kinds()
        if not enabled:
            messagebox.showwarning("No documents","Select Resume or Cover letter first.",parent=self)
            return None
        labels={KIND_RESUME:"Resume",KIND_COVER:"Cover letter"}
        specs={}
        skipped=[]
        for kind in enabled:
            spec,reasons=self._validate_material(kind)
            if spec is None:
                skipped.append(f"{labels[kind]}: "+"; ".join(reasons))
            else:
                specs[kind]=spec
        if not specs:
            detail="\n".join("· "+item for item in skipped)
            messagebox.showwarning(
                "Cannot generate documents",
                "No usable templates and rules. Preview unavailable.\n"+detail,
                parent=self,
            )
            return None
        resume_model=self._selected_model()
        cover_model=self._selected_cover_model()
        kind_models={
            KIND_RESUME:resume_model,
            KIND_COVER:cover_model,
        }
        job_count=len(jids)
        kind_names=[labels[kind] for kind in specs]
        per_material=self.generation_mode.current()+1
        calls=len(specs)*job_count*per_material
        warnings=[]
        for proto_kind,proto_spec in specs.items():
            for rules_kind,rules_spec in specs.items():
                if self._same_file(proto_spec[0],rules_spec[2]):
                    if proto_kind==rules_kind:
                        warnings.append(f"{labels[proto_kind]} uses the same file for template and rules")
                    else:
                        warnings.append(
                            f"{labels[proto_kind]} template and {labels[rules_kind]} rules use the same file"
                        )
        if len(specs)==1:
            only_kind=next(iter(specs))
            model=kind_models[only_kind]
            model_line=f"Model: {model}"
            execution_line=f"Mode: one document ({labels[only_kind]})"
        elif resume_model==cover_model:
            model=resume_model
            model_line=f"Model: {model}"
            execution_line="Mode: sequential (resume first, then letter)"
        else:
            model=resume_model
            model_line=f"Resume model: {resume_model}; Cover letter {cover_model}"
            execution_line="Mode: parallel (resume and letter together)"
        lines=[
            model_line,
            f"Jobs: {job_count}",
            f"Documents: {', '.join(kind_names)}",
            execution_line,
            f"Method: {GENERATION_MODES[per_material-1]}",
            f"Estimated calls: {job_count} jobs × {len(specs)} document types × {per_material} times = {calls} calls (per document per job: {per_material} )",
        ]
        if skipped:
            lines.append("Skipped automatically: ")
            lines.extend("· "+item for item in skipped)
        if warnings:
            lines.append(
                "Warning: "+"; ".join(dict.fromkeys(warnings))+", Check that the same file works for both purposes."
            )
        lines.append("Confirm to preview. No model calls before confirmation.")
        if not messagebox.askokcancel("Confirm documents","\n".join(lines),parent=self):
            return None
        return {
            "model":model,
            "cover_model":kind_models.get(KIND_COVER,model),
            "specs":specs,
            "calls":per_material,
            "jids":list(jids),
            "jobs":list(jobs),
        }

    def _sync_owner_text(self,specs):
        for kind,(proto,text,_rules) in specs.items():
            if kind==KIND_RESUME:
                self.resume=text
                self.resume_path=proto
                self.filename=proto.name[:35]
            elif kind==KIND_COVER:
                self.cover=text
                self.cover_path=proto
                self._cover_loaded_path=proto
        self._refresh_inspect_state()

    def _bind_refresh_on_destroy(self,window):
        def on_destroy(event):
            if event.widget is window:
                self._schedule_material_refresh()
        window.bind("<Destroy>",on_destroy,add="+")

    def _window_alive(self,window):
        if window is None:
            return False
        if getattr(window,"closed",False):
            return False
        exists=getattr(window,"winfo_exists",None)
        if not callable(exists):
            return True
        try:
            return bool(exists())
        except tk.TclError:
            return False

    def _preview_windows(self,preview):
        if preview is None:
            return []
        windows=getattr(preview,"windows",None)
        if isinstance(windows,dict):
            return [win for win in windows.values() if win is not None]
        return [preview]

    def _preview_alive(self,preview):
        return any(self._window_alive(win) for win in self._preview_windows(preview))

    def _raise_window(self,window):
        if not self._window_alive(window):
            return False
        for name in ("deiconify","lift","focus_set"):
            action=getattr(window,name,None)
            if not callable(action):
                continue
            try:
                action()
            except tk.TclError:
                if self._window_alive(window):
                    raise
                return False
        return self._window_alive(window)

    def _raise_live_preview(self):
        preview=getattr(self,"_preview",None)
        if not self._preview_alive(preview):
            self._preview=None
            return False
        raiser=getattr(preview,"raise_visible",None)
        if callable(raiser):
            try:
                if raiser():
                    return True
            except tk.TclError:
                if self._preview_alive(preview):
                    raise
                self._preview=None
                return False
        for window in self._preview_windows(preview):
            if self._raise_window(window):
                return True
        self._preview=None
        return False

    def _on_preview_destroyed(self,event,window):
        if getattr(event,"widget",None) is not window:
            return
        preview=getattr(self,"_preview",None)
        if preview is None:
            return
        windows=getattr(preview,"windows",None)
        if isinstance(windows,dict):
            if window in windows.values() and not self._preview_alive(preview):
                self._preview=None
        elif preview is window:
            self._preview=None

    def _track_preview(self,preview):
        self._preview=preview
        for window in self._preview_windows(preview):
            bind=getattr(window,"bind",None)
            if not callable(bind):
                continue
            try:
                bind("<Destroy>",lambda event,win=window:self._on_preview_destroyed(event,win),add="+")
            except tk.TclError:
                if self._window_alive(window):
                    raise

    def _raise_analysis_window(self):
        window=getattr(self,"_analysis_window",None)
        if not self._window_alive(window):
            self._analysis_window=None
            return False
        if not self._raise_window(window):
            self._analysis_window=None
            return False
        return True

    def _on_analysis_destroyed(self,event,window):
        if getattr(event,"widget",None) is not window:
            return
        if getattr(self,"_analysis_window",None) is window:
            self._analysis_window=None

    def close(self):
        self.destroy()

    def destroy(self):
        if self._raise_live_preview() or self._raise_analysis_window():
            return
        try:
            super().destroy()
        except tk.TclError:
            return

    def _open_preview(self,jids,jobs,specs,model,batch,cover_model=None,*,calls=1):
        if self._raise_live_preview():
            return
        self._sync_owner_text(specs)
        if len(specs)==2:
            if cover_model is None:
                cover_model=model
            try:
                from paired_materials import open_pair
            except ImportError:
                messagebox.showwarning(
                    "Cannot preview both documents",
                    "paired_materials.open_pair is missing. Cannot generate both documents.",
                    parent=self,
                )
                return
            try:
                controller=open_pair(
                    self,list(jids),list(jobs),specs,model,
                    cover_model=cover_model,calls=calls,
                )
            except ValueError as exc:
                messagebox.showwarning("Cannot preview both documents",str(exc),parent=self)
                return
            if controller is not None:
                self._track_preview(controller)
            return
        kind,(proto,text,rules)=next(iter(specs.items()))
        if batch:
            try:
                from batch_materials import BatchWindow
                window=BatchWindow(
                    self,
                    jids,
                    jobs,
                    proto,
                    text,
                    kind=kind,
                    rules_path=rules,
                    model=model,calls=calls,
                )
            except (ImportError,ValueError) as exc:
                messagebox.showwarning("Cannot open batch preview",str(exc),parent=self)
                return
            self._bind_refresh_on_destroy(window)
            self._track_preview(window)
            return
        try:
            window=ApplicationWindow(
                self,
                jids[0],
                proto,
                jobs[0],
                model=model,
                kind=kind,
                rules_path=rules,calls=calls,
            )
        except ValueError as exc:
            messagebox.showwarning("Cannot open preview",str(exc),parent=self)
            return
        self._track_preview(window)

    def open_application(self):
        if self._raise_live_preview():
            return
        picked=self._selected_jobs_for(False)
        if picked is None:
            return
        jids,jobs=picked
        result=self._preflight(jids,jobs)
        if result is None:
            return
        self._open_preview(
            result["jids"],result["jobs"],result["specs"],result["model"],False,
            cover_model=result["cover_model"],calls=result["calls"],
        )

    def open_batch(self):
        if self._raise_live_preview():
            return
        picked=self._selected_jobs_for(True)
        if picked is None:
            return
        jids,jobs=picked
        result=self._preflight(jids,jobs)
        if result is None:
            return
        self._open_preview(
            result["jids"],result["jobs"],result["specs"],result["model"],True,
            cover_model=result["cover_model"],calls=result["calls"],
        )

    def verify(self):
        selected=self.table.selection()
        if len(selected)!=1:
            return
        jid=selected[0]
        row=self.rows.get(jid)
        if not row or row.get("placeholder"):
            return
        job=row["job"]
        original_base=row.get("base")
        base=original_base or {}
        original_resume=self.resume
        original_resume_path=self.resume_path
        if not (base.get("matched") or base.get("missing")):
            return
        win=tk.Toplevel(self)
        win.title("Review skills · "+row["job"]["title"])
        win.transient(self)
        panel=ttk.Frame(win,padding=12)
        panel.pack(fill="both",expand=True)
        ttk.Label(panel,text="Changes affect this job in this window only. Choose Automatic to reset.").pack(anchor="w")
        notice=ttk.Label(panel,text="",foreground="#b00020")
        notice.pack(anchor="w",pady=(4,0))
        body=ScrolledText(panel,width=76,height=16,wrap="word")
        body.pack(pady=8,fill="both",expand=True)
        controls={}
        for source in ("matched","missing"):
            for item in base[source]:
                key=item["name"]
                body.insert("end",key+"   ")
                options=["Automatic","Not required"]
                if source=="matched": options.append("No resume evidence")
                choice=ttk.Combobox(body,values=options,state="readonly",width=16)
                choice.set(self.choices.get(jid,{}).get(key,"Automatic"))
                controls[key]=choice
                body.window_create("end",window=choice)
                body.insert("end","\nJob  "+item["jd"]+"\nResume  "+(item["resume"] or "No evidence found")+"\n\n")
        body.configure(state="disabled")
        def close():
            win.destroy()
        def apply():
            if not (
                self.rows.get(jid) is row
                and not row.get("placeholder")
                and row.get("job") is job
                and row.get("base") is original_base
                and self.resume==original_resume
                and self.resume_path==original_resume_path
            ):
                notice.config(
                    text="Job or match changed. Review discarded."
                )
                return
            self.ai.pop(jid,None)
            self.choices[jid]={k:w.get() for k,w in controls.items()}
            self.rows[jid]=apply_choices(row["job"],base,self.choices[jid])
            self.populate(ordered(self.rows.values()),jid)
            close()
        win.protocol("WM_DELETE_WINDOW",close)
        ttk.Button(panel,text="Apply & rerank",command=apply).pack(side="right")
        ttk.Button(panel,text="Cancel",command=close).pack(side="left")

    def open_job(self):
        if self._raise_live_preview() or self._raise_analysis_window():
            return
        selected=self.table.selection()
        if not selected:
            return
        jid=selected[0]
        self.destroy()
        self.page.reload(jid)

    def inspect_text(self):
        if not self.resume.strip():
            return
        self.show_text("Parsed resume · Local only",self.resume)

    def full_jd(self):
        job=self.rows[self.table.selection()[0]]["job"]
        self.show_text(job["title"]+" · "+job["company"],job["jd"])

    def show_text(self,title,text):
        win=tk.Toplevel(self)
        win.title(title)
        win.transient(self)
        def close():
            win.destroy()
        win.protocol("WM_DELETE_WINDOW",close)
        ttk.Button(win,text="Back to matches",command=close).pack(side="bottom",pady=6)
        box=ScrolledText(win,wrap="word",width=85,height=28,padx=12,pady=12)
        box.pack(fill="both",expand=True)
        replace(box,text)

    def preview(self):
        if self._raise_analysis_window():
            return
        selected=self.table.selection()
        if len(selected)!=1:
            return
        jid=selected[0]
        row=self.rows.get(jid)
        if not row or row.get("placeholder") or not self.resume.strip():
            return
        job=row["job"]
        original_job=job
        original_groups=row.get("groups")
        original_resume=self.resume
        original_resume_path=self.resume_path
        win=tk.Toplevel(self)
        self._analysis_window=win
        win.bind("<Destroy>",lambda event:self._on_analysis_destroyed(event,win),add="+")
        win.title("DeepSeek · "+job["title"])
        width=max(360,min(760,win.winfo_screenwidth()-60))
        height=max(320,min(680,win.winfo_screenheight()-100))
        win.geometry(f"{width}x{height}")
        win.transient(self)
        sending=False
        def close():
            if sending:
                if self._window_alive(win):
                    info.config(text="Wait for analysis to finish before closing.")
                return
            if getattr(self,"_analysis_window",None) is win:
                self._analysis_window=None
            win.destroy()
        win.protocol("WM_DELETE_WINDOW",close)
        panel=ttk.Frame(win,padding=12)
        panel.pack(fill="both",expand=True)
        ttk.Label(panel,text="After confirmation only these two fields go to the DeepSeek API. Charges apply. Contact removal is best effort. Check names and other personal data.",wraplength=700).pack(anchor="w")
        footer=ttk.Frame(panel)
        footer.pack(side="bottom",fill="x",pady=(6,0))
        bar=ttk.Frame(footer)
        bar.pack(side="bottom",fill="x")
        cancel=ttk.Button(bar,text="Cancel",command=close)
        cancel.pack(side="left")
        confirm=ttk.Button(bar,text="Send and analyze")
        confirm.pack(side="right")
        info=ttk.Label(footer,text="Uses the key in Models & location. Checks balance before sending.",wraplength=690)
        info.pack(anchor="w",pady=(0,4))
        tabs=ttk.Notebook(panel)
        tabs.pack(fill="both",expand=True,pady=(6,0))
        boxes=[]
        for title,body in zip(("Job text","Resume text"),review_inputs(job,self.resume)):
            tab=ttk.Frame(tabs,padding=(0,4))
            tabs.add(tab,text=title)
            box=ScrolledText(tab,width=80,height=8,wrap="word")
            box.insert("1.0",body)
            box.pack(fill="both",expand=True)
            boxes.append(box)
        def row_current():
            current=self.rows.get(jid)
            return (
                current is row
                and not current.get("placeholder")
                and current.get("job") is original_job
                and current.get("groups") is original_groups
                and self.resume==original_resume
                and self.resume_path==original_resume_path
            )
        def send():
            nonlocal sending
            if sending:
                return
            if not row_current():
                info.config(text="Preview expired. Job or match changed. Nothing sent.")
                confirm.config(state="disabled")
                return
            key=getattr(self.page,"model_key",lambda:"")().strip()
            if not key:
                info.config(text="Cancel and enter a key in Models & location.")
                return
            args=[box.get("1.0","end-1c").strip() for box in boxes]
            sending=True
            for widget in [confirm,cancel,*boxes]: widget.config(state="disabled")
            info.config(text="Checking balance and analyzing. Do not resubmit…")
            results=queue.Queue()
            groups=dict(row["groups"])
            def work():
                try: results.put((True,analyse(key,*args,groups)))
                except ApiError as exc: results.put((False,str(exc)))
                except Exception: results.put((False,"Analysis interrupted. Check model settings."))
            def poll():
                nonlocal sending
                if not self._window_alive(win):
                    return
                if results.empty():
                    try:
                        win.after(150,poll)
                    except tk.TclError:
                        if self._window_alive(win):
                            raise
                    return
                ok,result=results.get()
                sending=False
                if not row_current():
                    info.config(text="Preview expired. Job or match changed. Results discarded.")
                    cancel.config(state="normal")
                    confirm.config(state="disabled")
                    return
                if ok:
                    self.ai[jid]=result
                    self.show()
                    close()
                else:
                    info.config(text=result)
                    for widget in [confirm,cancel,*boxes]: widget.config(state="normal")
            threading.Thread(target=work,daemon=True).start()
            poll()
        confirm.configure(command=send)
