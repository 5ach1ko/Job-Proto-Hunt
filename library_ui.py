import json
import logging
import os
import queue
from pathlib import Path
import sqlite3
import threading
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, simpledialog
from library import job_links, SOURCE_FILTERS
from cross_posts import group_posts
from search_sites import parse_post
from tkinter.scrolledtext import ScrolledText
import webbrowser
from library import Library, DATABASE, BRANDS, STATUSES, domain, matches, import_files
from material_paths import (
    MATERIAL_NONE,
    MATERIAL_STATUSES,
    find_folder,
    material_status,
)
from description_ui import DescriptionDialog
import gmail_sync
import jd_inbox
from job_sort import SortState, job_date, local_date, sort_datetime, sort_number, sort_text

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

INK="#143247"
TEAL="#007666"
BG="#f2f6f7"
FONT=("Segoe UI",10)
PREF_EML_DIR="library.eml_dir"
PREF_MAIL_DIR="library.mail_dir"
PREF_OAUTH_JSON="gmail.oauth_json_dir"
PREF_GMAIL_LABELS="gmail.labels"
_EDITOR_SNAPSHOT_FIELDS=(
    "title","company","location","company_address","apply_url","jd","jd_label",
    "jd_origin","jd_page","jd_preview","stage","deleted","updated_at",
)


def _alive(window):
    if window is None:
        return False
    exists=getattr(window,"winfo_exists",None)
    if not callable(exists):
        return True
    try:
        return bool(exists())
    except (tk.TclError,AttributeError):
        return False


def _preview_job_ids(preview):
    if preview is None:
        return set()
    windows=getattr(preview,"windows",None)
    members=list(windows.values()) if isinstance(windows,dict) else [preview]
    ids=set()
    for window in members:
        if window is None or getattr(window,"closed",False):
            continue
        records=getattr(window,"records",None)
        if isinstance(records,dict):
            ids.update(str(jid) for jid in records if jid is not None)
        jid=getattr(window,"jid",None)
        if jid is not None:
            ids.add(str(jid))
    return ids


def _job_snapshot(job):
    if not isinstance(job,dict):
        return None
    return tuple(job.get(key) for key in _EDITOR_SNAPSHOT_FIELDS)


def _deiconify(window):
    try:
        state=window.state()
    except (tk.TclError,AttributeError):
        return True
    if state not in ("withdrawn","iconic"):
        return True
    try:
        window.deiconify()
    except (tk.TclError,AttributeError):
        return False
    return True


def _present_window(window):
    if not _alive(window):
        return False
    _deiconify(window)
    try:
        window.lift()
    except (tk.TclError,AttributeError):
        return False
    return True


def _present_fit_window(window):
    if not _alive(window):
        return False
    presented=_present_window(window)
    preview=getattr(window,"_preview",None)
    alive=getattr(window,"_preview_alive",None)
    if callable(alive) and alive(preview):
        raiser=getattr(window,"_raise_live_preview",None)
        if callable(raiser):
            raiser()
    analysis=getattr(window,"_analysis_window",None)
    if _alive(analysis):
        _present_window(analysis)
    return presented


def _bind_destroy_cleanup(window,callback):
    bind=getattr(window,"bind",None)
    if not callable(bind):
        return
    def on_destroy(event):
        if getattr(event,"widget",None) is window:
            callback()
    try:
        bind("<Destroy>",on_destroy,add="+")
    except (tk.TclError,AttributeError):
        logging.warning("window destroy cleanup bind failed")


def button(parent, text, command, primary=False):
    w=tk.Button(parent,text=text,command=command,bg=TEAL if primary else "white",
                fg="white" if primary else INK,relief="flat",font=FONT,
                activebackground="#c8e6e2",padx=8,pady=5,cursor="hand2")
    w.pack(side="left",padx=(0,7))
    return w


def combo(parent,values,width,callback):
    w=ttk.Combobox(parent,state="readonly",values=values,width=width,font=FONT)
    w.current(0)
    w.pack(side="left",padx=(0,8))
    w.bind("<<ComboboxSelected>>",callback)
    return w


def put(widget,value):
    widget.config(state="normal")
    widget.delete("1.0","end")
    widget.insert("1.0",value)
    widget.config(state="disabled")


class LibraryPage(tk.Frame):
    SORT_DEFAULTS={"Job title":False,"Company":False,"Added":True,"Resume":False}
    _optimize_window=None
    _fit_window=None
    _gmail_window=None
    _report_window=None
    _description_dialog=None
    _batch_dialog=None
    _editor_windows=None
    _closed=False

    def __init__(self,parent,path=DATABASE):
        super().__init__(parent,bg=BG,padx=18,pady=12)
        self.path=path
        self.db=Library(path)
        self.busy=False
        self._fit_window=None
        self._optimize_window=None
        self._gmail_window=None
        self._report_window=None
        self._description_dialog=None
        self._batch_dialog=None
        self._editor_windows={}
        self._closed=False
        self.notes=["No imports yet. Select one or more LinkedIn, SEEK or Indeed job alerts (.eml)."]
        self.jobs={}
        self.selected=None
        self.view="active"
        self.checked=set()
        self._visible_ids=[]
        self._material_labels={}
        self._material_dirty=False
        self._suspend_filter=False
        self.sort_state=SortState(self.SORT_DEFAULTS)
        bar=tk.Frame(self,bg=BG)
        bar.pack(fill="x")
        self.actions=[button(bar,"Sync Gmail",self.gmail,True),button(bar,"Import email",self.files),button(bar,"Import folder",self.folder),
                      button(bar,"Add job",lambda:self.editor(None))]
        button(bar,"Import report",self.report)
        
        self.quick_fill_button=tk.Button(bar,text="Fill missing JDs (0)",command=self.quick_fill_missing,
                                         bg=TEAL,fg="white",relief="flat",font=FONT,
                                         activebackground="#c8e6e2",padx=8,pady=5,cursor="hand2")
        self.quick_fill_button.pack(side="right",padx=(0,12))
        filters=tk.Frame(self,bg=BG)
        filters.pack(fill="x",pady=10)
        self.query=tk.StringVar()
        tk.Label(filters,text="Search",bg=BG,fg=INK,font=FONT).pack(side="left")
        ttk.Entry(filters,textvariable=self.query,width=17,font=FONT).pack(side="left",padx=8)
        self.source=combo(filters,SOURCE_FILTERS,16,self.filter)
        self.result=combo(filters,["All jobs","Keep","Skip","Check","Incomplete JD","Pending","Review"],14,self.filter)
        self.stage_filter=combo(filters,["All stages",*STATUSES],13,self.filter)
        button(filters,"Reset",self.reset)
        self.fit_button=button(filters,"Generate",self.fit,True)
        self.actions.append(self.fit_button)
        self.optimize_button=button(filters,"Optimize",self.optimize,True)
        self.actions.append(self.optimize_button)
        self.source_bar=tk.Frame(self,bg=BG)
        self.source_bar.pack(fill="x",pady=(0,8))
        tk.Label(self.source_bar,text="Source",bg=BG,fg=INK,font=FONT).pack(side="left",padx=(0,8))
        self.source_buttons={}
        for value in SOURCE_FILTERS:
            label="All" if value=="All sources" else value
            shortcut=tk.Button(self.source_bar,text=label,command=lambda v=value:self.choose_source(v),
                               bg="white",fg=INK,relief="flat",font=FONT,activebackground="#c8e6e2",
                               padx=10,pady=3,cursor="hand2")
            shortcut.pack(side="left",padx=(0,6))
            self.source_buttons[value]=shortcut
        self.view_bar=tk.Frame(self,bg=BG)
        self.view_bar.pack(fill="x",pady=(0,6))
        tk.Label(self.view_bar,text="View",bg=BG,fg=INK,font=FONT).pack(side="left",padx=(0,8))
        self.view_buttons={}
        for value,label in (("active","Jobs"),("deleted","Trash")):
            shortcut=tk.Button(self.view_bar,text=label,command=lambda v=value:self.set_view(v),
                               bg="white",fg=INK,relief="flat",font=FONT,activebackground="#c8e6e2",
                               padx=10,pady=3,cursor="hand2")
            shortcut.pack(side="left",padx=(0,6))
            self.view_buttons[value]=shortcut
        self.material_filter=combo(self.view_bar,["All documents",*MATERIAL_STATUSES],16,self.filter)
        self.combine_posts=tk.BooleanVar(self,value=True)
        self.group_toggle=ttk.Checkbutton(self.view_bar,text="Group duplicates",
                                          variable=self.combine_posts,command=self.toggle_grouping)
        self.group_toggle.pack(side="left",padx=8)
        self.selection_bar=tk.Frame(self,bg=BG)
        self.selection_bar.pack(fill="x",pady=(0,8))
        self.selection_row=tk.Frame(self.selection_bar,bg=BG)
        self.selection_row.pack(fill="x")
        self.summary=tk.Label(self.selection_row,text="",font=FONT,bg=BG,fg=TEAL)
        self.summary.pack(side="right")
        self.select_all_button=button(self.selection_row,"Select all",self.select_all_visible)
        self.clear_button=button(self.selection_row,"Clear",self.clear_checks)
        self.checked_label=tk.Label(self.selection_row,text="Selected 0 / Shown 0",font=FONT,bg=BG,fg=INK)
        self.checked_label.pack(side="left",padx=(0,12))
        self.fill_button=button(self.selection_row,"Fill JD",self.fill_selected,True)
        self.refresh_button=button(self.selection_row,"Refetch JD",self.refresh_selected)
        self.action_holder=tk.Frame(self.selection_row,bg=BG)
        self.action_holder.pack(side="left")
        self.trash_button=button(self.action_holder,"Move to trash",self.move_to_trash)
        self.restore_button=button(self.action_holder,"Restore",self.restore_checked)
        self.restore_button.pack_forget()
        self.purge_button=button(self.action_holder,"Delete forever",self.purge_checked)
        self.purge_button.pack_forget()
        self.restore_button.config(state="disabled")
        self.purge_button.config(state="disabled")
        box=ttk.Panedwindow(self,orient="horizontal")
        box.pack(fill="both",expand=True)
        left=tk.Frame(box,bg="white",width=590)
        right=tk.Frame(box,bg="white",padx=14,pady=12,width=365)
        box.add(left,weight=1)
        box.add(right,weight=0)
        style=ttk.Style(self)
        style.configure("Jobs.Treeview",rowheight=34,font=FONT,background="white",foreground=INK)
        style.map("Jobs.Treeview",background=[("selected","#14695e")],foreground=[("selected","white")])
        fields=["Pick","Job title","Company","Resume","Added","Source","Decision","Eligibility","JD","Stage"]
        self.tree=ttk.Treeview(left,show="headings",columns=fields,selectmode="browse",style="Jobs.Treeview")
        for name,width in zip(fields,[36,168,122,124,116,105,88,100,102,106]):
            options={"text":"Documents" if name=="Resume" else name}
            if name in self.SORT_DEFAULTS:
                options["command"]=lambda column=name:self.sort_by(column)
            self.tree.heading(name,**options)
            self.tree.column(name,width=width,minwidth=width,stretch=name in ("Job title","Company"))
        self.material_column="#"+str(fields.index("Resume")+1)
        self.tree.heading("Pick",text="☐",command=self.toggle_all_visible)
        self.tree.tag_configure("odd",background="#f1f7f7")
        for orient,side,axis in [("horizontal","bottom","x"),("vertical","right","y")]:
            scroll=ttk.Scrollbar(left,orient=orient,command=getattr(self.tree,axis+"view"))
            scroll.pack(side=side,fill=axis)
            self.tree.configure(**{axis+"scrollcommand":scroll.set})
        self.tree.pack(fill="both",expand=True)
        self.tree.bind("<<TreeviewSelect>>",self.display)
        self.tree.bind("<Button-1>",self._on_tree_click)
        self.empty=tk.Label(left,text="",bg="white",fg="#476573",font=FONT,justify="center")
        self.heading=tk.Label(right,font=("Segoe UI",13,"bold"),fg=INK,bg="white",
                              anchor="w",justify="left",wraplength=330)
        self.heading.pack(fill="x")
        right.bind("<Configure>",lambda e:self.heading.configure(wraplength=max(200,e.width-34)))
        commands=tk.Frame(right,bg="white")
        commands.pack(fill="x",pady=7)
        self.acquire=button(commands,"Get JD",self.acquire_description,True)
        self.edit=button(commands,"Edit",lambda:self.editor(self.selected))
        self.stage=combo(commands,STATUSES,13,self.change_stage)
        folder_row=tk.Frame(right,bg="white")
        folder_row.pack(fill="x",pady=(0,7))
        self.open_folder=button(folder_row,"Open folder",self.open_selected_folder)
        self.add_post=button(folder_row,"Link post",self.add_post_link)
        self.details=ScrolledText(right,wrap="word",font=FONT,fg=INK,bg="white",width=32,height=9,
                                  relief="flat",spacing3=4)
        self.details.pack(fill="both",expand=True)
        links=tk.Frame(right,bg="white")
        links.pack(fill="x",pady=(8,0))
        self.open=button(links,"Open link",self.open_link,True)
        self.links=combo(links,["No link"],20,lambda e:None)
        self.footer=tk.Label(self,bg=BG,fg=INK,font=FONT,anchor="w",
            text="Use Browser import for LinkedIn, SEEK and Indeed results. Select a job to switch between posts.")
        self.footer.pack(fill="x",pady=(8,0))
        self.query.trace_add("write",self.filter)
        self._foreground_after_id=None
        self._material_batch_depth=0
        self._foreground_refresh_pending=False
        top=self.winfo_toplevel()
        for event_name in ("<FocusIn>","<Map>","<Visibility>"):
            top.bind(event_name,self._schedule_window_foreground,add="+")
        self.reload()

    def toggle_grouping(self):
        if self.source.get() in ("Multiple sources","Single source"):
            self.source.current(0)
        self.checked.clear()
        self.reload()

    def reload(self,jid=None):
        ids=self.db.deleted_ids() if self.view=="deleted" else self.db.ids()
        self.jobs={i:self.db.detail(i) for i in ids}
        self.group_toggle.configure(state="normal" if self.view=="active" else "disabled")
        if self.view=="active" and self.combine_posts.get():
            self.jobs=group_posts(self.jobs)
            target=jid or self.selected
            if target and target not in self.jobs:
                jid=next((key for key,j in self.jobs.items() if target in j.get("grouped_ids",())),None)
        if jid in self.jobs:
            self.selected=jid
        elif self.selected not in self.jobs:
            self.selected=None
        self.filter()
        if self._suspend_filter:
            self.refresh_materials()

    def _clear_filters(self):
        self._suspend_filter=True
        try:
            for w in (self.source,self.result,self.stage_filter,self.material_filter): w.current(0)
            self.query.set("")
        finally:
            self._suspend_filter=False

    def reset(self):
        self._clear_filters()
        self.filter()

    def set_view(self,view):
        if view not in ("active","deleted") or self.busy:
            return
        changed=view!=self.view
        self.view=view
        self.checked.clear()
        self.selected=None
        if changed:
            self._clear_filters()
        self.reload()

    def show_deleted(self):
        self.set_view("deleted")

    def show_active(self):
        self.set_view("active")

    def choose_source(self,value):
        self._link_scope=None
        values=[str(v) for v in self.source["values"]]
        self.source.current(values.index(value) if value in values else 0)
        self.filter()

    def update_source_buttons(self,counts,active):
        for value,w in self.source_buttons.items():
            label="All" if value=="All sources" else value
            w.config(text=f"{label} {counts.get(value,0)}",
                     bg=TEAL if value==active else "white",
                     fg="white" if value==active else INK)

    def update_view_buttons(self):
        try:
            deleted=len(self.db.deleted_ids())
        except sqlite3.Error:
            deleted=0
        labels={"active":"Jobs","deleted":f"Trash {deleted}"}
        for value,w in self.view_buttons.items():
            active=value==self.view
            w.config(text=labels[value],bg=TEAL if active else "white",
                     fg="white" if active else INK)

    def _job_matches(self,j,query="",source="All sources",result="All jobs",stage="All stages",
                     material="All documents",materials=None):
        if self.view=="deleted":
            matched=matches(j,query,source,result,stage,include_deleted=True,
                            include_archived=(stage=="All stages"))
        else:
            matched=matches(j,query,source,result,stage)
        if not matched or material not in MATERIAL_STATUSES:
            return matched
        if materials is not None:
            label=materials.get(j["job_id"])
        else:
            label=self._material_label(j)
        return label==material

    def _on_tree_click(self,event):
        if self.busy:
            return "break"
        if self.tree.identify_region(event.x,event.y)!="cell":
            return None
        column=self.tree.identify_column(event.x)
        jid=self.tree.identify_row(event.y)
        if column=="#1":
            if jid:
                self.toggle_check(jid)
            return "break"
        if column==getattr(self,"material_column",""):
            if jid:
                self._open_material_cell(jid)
            return None
        return None

    on_tree_click=_on_tree_click

    def toggle_check(self,jid):
        if jid not in self._visible_ids:
            return
        if jid in self.checked:
            self.checked.remove(jid)
        else:
            self.checked.add(jid)
        self._refresh_checks((jid,))

    def select_all_visible(self):
        if self.busy:
            return
        rows=[jid for jid in self._visible_ids if jid not in self.checked]
        self.checked.update(rows)
        self._refresh_checks(rows)

    select_all=select_all_visible

    def clear_checks(self):
        if self.busy:
            return
        rows=[jid for jid in self._visible_ids if jid in self.checked]
        self.checked.clear()
        self._refresh_checks(rows)

    clear_selection=clear_checks

    def visible_checked_ids(self):
        return [jid for jid in self._visible_ids if jid in self.checked]

    visible_checked=visible_checked_ids
    checked_ids=visible_checked_ids

    def toggle_all_visible(self):
        if self.busy or not self._visible_ids:
            return
        if not all(jid in self.checked for jid in self._visible_ids):
            self.select_all_visible()
            return
        self.checked.difference_update(self._visible_ids)
        self._refresh_checks(self._visible_ids)

    def _update_check_heading(self):
        all_checked=bool(self._visible_ids) and all(jid in self.checked for jid in self._visible_ids)
        self.tree.heading("Pick",text="☑" if all_checked else "☐")

    def _refresh_checks(self,rows=None):
        for jid in (self.tree.get_children() if rows is None else rows):
            self.tree.set(jid,"Pick","☑" if jid in self.checked else "☐")
        self._update_check_heading()
        self._update_selection_actions()

    def _update_selection_actions(self):
        visible=self._visible_ids
        checked_count=sum(1 for jid in visible if jid in self.checked)
        self.checked_label.config(text=f"Selected {checked_count} / Shown {len(visible)}")
        busy=self.busy
        self.select_all_button.config(state="normal" if visible and not busy else "disabled")
        self.clear_button.config(state="normal" if checked_count and not busy else "disabled")
        if self.view=="deleted":
            self.trash_button.pack_forget()
            self.trash_button.config(state="disabled")
            state="normal" if checked_count and not busy else "disabled"
            self.restore_button.config(state=state)
            self.purge_button.config(state=state)
            if not self.restore_button.winfo_manager():
                self.restore_button.pack(side="left",padx=(0,7))
            if not self.purge_button.winfo_manager():
                self.purge_button.pack(side="left",padx=(0,7))
        else:
            self.restore_button.pack_forget()
            self.purge_button.pack_forget()
            self.restore_button.config(state="disabled")
            self.purge_button.config(state="disabled")
            self.trash_button.config(state="normal" if checked_count and not busy else "disabled")
            if not self.trash_button.winfo_manager():
                self.trash_button.pack(side="left",padx=(0,7))
        self.fit_button.config(state="normal" if not busy and self.view=="active" else "disabled")
        self.optimize_button.config(state="normal" if not busy and self.view=="active" else "disabled")
        active_checked=bool(checked_count and not busy and self.view=="active")
        self.fill_button.config(state="normal" if active_checked else "disabled")
        self.refresh_button.config(state="normal" if active_checked and self.linkedin_scope_allowed() else "disabled")

    def linkedin_scope_allowed(self):
        try:
            current=self.source.get()
        except Exception:
            return False
        return current in ("All sources",BRANDS["linkedin"])

    def quick_fill_ids(self):
        if self.view!="active" or not self.linkedin_scope_allowed():
            return []
        jobs=[self.jobs[jid] for jid in self._visible_ids if jid in self.jobs]
        return [jid for jid,_ in jd_inbox.targets(jobs,True)]

    def _update_quick_fill(self):
        ids=self.quick_fill_ids()
        self.quick_fill_button.config(
            text=f"Fill missing JDs ({len(ids)})",
            state="normal" if ids and not self.busy else "disabled")

    def quick_fill_missing(self):
        if self.busy:
            return
        progress=self._active_auto_jd_window()
        if progress is not None:
            _present_window(progress)
            return
        ids=self.quick_fill_ids()
        if not ids:
            return
        from batch_ui import Batch
        from auto_jd import launch
        batch=Batch(self,selected_ids=ids)
        launch(batch,None,True)

    def _selected_for_action(self,view):
        if self.busy or self.view!=view:
            return []
        return self.visible_checked_ids()

    def _destructive_blocker(self,ids,action):
        optimize=getattr(self,"_optimize_window",None)
        if _alive(optimize) and (
                getattr(optimize,"busy",False) or getattr(optimize,"_confirming",False)):
            return f"Optimization in progress. Cannot {action}.Finish or stop optimization first."
        fit=getattr(self,"_fit_window",None)
        if _alive(fit):
            preview=getattr(fit,"_preview",None)
            checker=getattr(fit,"_preview_alive",None)
            if callable(checker) and checker(preview):
                active=_preview_job_ids(preview)
                if not active or any(str(jid) in active for jid in ids):
                    return f"Generating documents. Cannot {action}.Finish or close the preview first."
        return ""

    def _active_auto_jd_window(self):
        state=getattr(self,"_auto_jd_progress",None)
        if isinstance(state,dict) and not state.get("done"):
            window=state.get("win")
            if _alive(window):
                return window
        return None

    def _trash_result(self,ids,title,operation,message):
        try:
            count=operation(ids)
        except (KeyError,ValueError,sqlite3.Error) as exc:
            return messagebox.showerror(title,str(exc),parent=self)
        self.checked.clear()
        self.reload()
        self.footer.config(text=message.format(count=count))

    def move_to_trash(self):
        ids=self._selected_for_action("active")
        if not ids:
            return
        entries=[key for jid in ids for key in self.jobs[jid].get("grouped_ids",(jid,))]
        if len(entries)>len(ids) and not messagebox.askyesno("Move to trash",
                f"Selected {len(ids)} jobs include cross-site duplicates with {len(entries)} underlying records. Move all to trash?"
                "\nTo remove just one, turn off Group duplicates first.",parent=self):
            return
        ids=entries
        reason=self._destructive_blocker(ids,"Move to trash")
        if reason:
            return messagebox.showwarning("Cannot move to trash yet",reason,parent=self)
        self._trash_result(ids,"Could not move to trash",self.db.soft_delete,
                           "Moved {count} jobs to trash.")

    trash_selected=move_to_trash
    move_checked_to_trash=move_to_trash

    def restore_checked(self):
        ids=self._selected_for_action("deleted")
        if not ids:
            return
        self._trash_result(ids,"Restore failed",self.db.restore,
                           "Restored {count} jobs with progress intact.")

    restore_selected=restore_checked
    restore=restore_checked

    def purge_checked(self):
        ids=self._selected_for_action("deleted")
        if not ids:
            return
        reason=self._destructive_blocker(ids,"Delete forever")
        if reason:
            return messagebox.showwarning("Cannot delete yet",reason,parent=self)
        count=len(ids)
        prompt=(f"Confirm permanent deletion of {count} jobs, their data and queue entries.\n"
                "This cannot be undone. Continue?")
        if not messagebox.askyesno("Delete permanently",prompt,parent=self):
            return
        self._trash_result(ids,"Permanent deletion failed",self.db.purge,
                           "Permanently deleted {count} jobs.")

    delete_permanently=purge_checked
    purge=purge_checked

    def _update_sort_headings(self):
        for name in self.SORT_DEFAULTS:
            display="Documents" if name=="Resume" else name
            self.tree.heading(name,text=display+self.sort_state.arrow(name))

    def _apply_sort(self,items,materials=None):
        column=self.sort_state.column
        if not column:
            return list(items)
        descending=self.sort_state.descending
        if column=="Job title":
            return sort_text(items,lambda j:j.get("title"),descending)
        if column=="Company":
            return sort_text(items,lambda j:j.get("company"),descending)
        if column=="Added":
            return sort_datetime(items,job_date,descending)
        if column=="Resume":
            if materials is None:
                materials={j["job_id"]:self._material_label(j) for j in items}
            return sort_number(items,lambda j:MATERIAL_STATUSES.index(
                materials.get(j["job_id"],MATERIAL_NONE)),descending)
        return list(items)

    def sort_by(self,column):
        if column not in self.SORT_DEFAULTS or self.busy:
            return
        self.sort_state.click(column)
        self._update_sort_headings()
        self.filter()
        self.tree.yview_moveto(0)

    def filter(self,*_):
        if _ and getattr(_[0],"widget",None) is self.source:
            self._link_scope=None
        if self._suspend_filter:
            return
        self._render_filtered()

    def _render_filtered(self,materials=None):
        if materials is None:
            materials={jid:self._material_label(job) for jid,job in self.jobs.items()}
        self._material_labels=dict(materials)
        self._material_dirty=False
        keep_selected=self.selected
        if not keep_selected:
            selection=self.tree.selection()
            keep_selected=selection[0] if selection else None
        self.tree.delete(*self.tree.get_children())
        query,source=self.query.get(),self.source.get()
        result,stage=self.result.get(),self.stage_filter.get()
        material=self.material_filter.get()
        counts={key:0 for key in self.source_buttons}
        for j in self.jobs.values():
            if not self._job_matches(j,query,"All sources",result,stage,material,materials):
                continue
            counts["All sources"]+=1
            counts["Multiple sources" if len(j["brands"])>1 else "Single source"]+=1
            for brand in BRANDS.values():
                if brand in j["brands"]:
                    counts[brand]=counts.get(brand,0)+1
        self.update_source_buttons(counts,source)
        items=[j for j in self.jobs.values()
               if self._job_matches(j,query,source,result,stage,material,materials)]
        items=self._apply_sort(items,materials)
        self._visible_ids=[j["job_id"] for j in items]
        labels={" / ".join(j["brands"]) for j in items}
        width=max([93]+[int(self.tk.call("font","measure",FONT,label))+20 for label in labels])
        self.tree.column("Source",width=width,minwidth=width)
        self.checked.intersection_update(self._visible_ids)
        for n,j in enumerate(items):
            a=j["analysis"]
            checked="☑" if j["job_id"] in self.checked else "☐"
            self.tree.insert("","end",iid=j["job_id"],tags=("odd" if n%2 else "even",),
                values=(checked,j["title"] or "Unknown",j["company"] or "—",
                materials.get(j["job_id"],MATERIAL_NONE),
                local_date(job_date(j)) or "—"," / ".join(j["brands"]),
                a["decision"]+(" *" if j["review"] else ""),a["identity"],j["jd_label"],j["stage"]))
        self.summary.config(text=f"Showing {len(items)} / {len(self.jobs)}    Incomplete JD {sum(j['jd_label']!='Confirmed' for j in items)}")
        if items:
            self.empty.place_forget()
            target=keep_selected if keep_selected and self.tree.exists(keep_selected) else items[0]["job_id"]
            self.tree.selection_set(target)
            self.tree.see(target)
        else:
            if self.view=="deleted":
                self.empty.config(text="No matching jobs in Trash. Reset filters." if self.jobs else "Trash is empty.")
            else:
                self.empty.config(text="No matches. Reset filters." if self.jobs else
                    "Start with a job alert\n\nImport an .eml file or add a job and description manually.")
            self.empty.place(relx=.5,rely=.45,anchor="center")
        self._update_check_heading()
        self.update_view_buttons()
        self.display()
        self._update_quick_fill()

    def display(self,*_):
        selection=self.tree.selection()
        self.selected=selection[0] if selection else None
        j=self.jobs.get(self.selected)
        deleted=bool(j and j.get("deleted"))
        editable=bool(j and not self.busy and self.view=="active" and not deleted)
        self.edit.configure(state="normal" if editable else "disabled")
        self.acquire.configure(state="normal" if editable else "disabled")
        self.add_post.configure(state="normal" if editable else "disabled")
        self.stage.configure(state="readonly" if editable else "disabled")
        scope=(self.selected,self.source.get())
        previous_url=self.urls.get(self.links.get()) if getattr(self,"_link_scope",None)==scope else None
        self._link_scope=scope
        self.urls={}
        if j:
            a=j["analysis"]
            self.heading.config(text=j["title"] or "Unknown job")
            self.stage.set(j["stage"])
            lines=[j["company"] or "Company not listed",j["location"] or "Location not listed",
                   "Source  ·  "+" / ".join(j["brands"]),"",a["decision"]+"  ·  Eligibility "+a["identity"]]
            if deleted:
                lines[4:4]=["Deleted · Restore to recover progress or delete forever",""]
            if "grouped_ids" in j:
                lines[3:3]=["Grouped across sites · "+str(len(j["grouped_ids"]))+" records share application status.",
                            "Turn off Group duplicates to see each description."]
            if j["review"]: lines.append("Review needed:  "+(j["review_reason"] or "Requirements may conflict"))
            lines.extend("• "+r["detail"] for r in a["reasons"])
            if a["jd_pending"]:
                lines.extend(["","Preliminary results. Click Get JD or import from search results."])
                if j.get("jd_preview"):
                    lines.append("Description received. Click Get JD to review and save.")
            if j.get("jd_origin"):
                lines.append("JD Source  ·  "+j["jd_origin"])
            lines.extend(["","Description  ·  "+j["jd_label"],j["jd"] or "Incomplete"])
            self.urls=job_links(j,self.source.get())
            lines.extend(["","Link source",*[k+"  "+(domain(v) or "Unavailable") for k,v in self.urls.items()]])
            put(self.details,"\n".join(lines))
        else:
            self.heading.config(text="Job details")
            self.stage.set("")
            put(self.details,"Select a job to see its location, screening reasons and application link.")
        self.links.configure(values=list(self.urls) or ["No link"])
        choices=list(self.urls.values())
        self.links.current(choices.index(previous_url) if previous_url in choices else 0)
        self.open.configure(state="normal" if self.urls else "disabled")
        self._update_selection_actions()
        self._update_folder_action()

    def _job_folder(self,job):
        if not job:
            return None
        try:
            folder=find_folder(job)
        except Exception:
            return None
        if folder is None:
            return None
        try:
            return Path(folder).expanduser()
        except (OSError,RuntimeError,TypeError,ValueError):
            return None

    def _material_label(self,job):
        folder=self._job_folder(job)
        return material_status(folder) if folder is not None else MATERIAL_NONE

    def _update_folder_action(self):
        job=self.jobs.get(self.selected)
        has_folder=self._job_folder(job) is not None
        self.open_folder.configure(state="normal" if has_folder else "disabled")

    def refresh_materials(self):
        try:
            children=self.tree.get_children()
        except tk.TclError:
            return
        material=self.material_filter.get()
        if not self._suspend_filter and (material in MATERIAL_STATUSES or self.sort_state.column=="Resume"):
            self._render_filtered()
            return
        materials={}
        for jid in children:
            label=self._material_label(self.jobs.get(jid))
            materials[jid]=label
            try:
                self.tree.set(jid,"Resume",label)
            except tk.TclError:
                return
        self._material_labels.update(materials)
        self._material_dirty=False
        self._update_folder_action()

    def mark_material_exported(self,jid,folder=None):
        if jid is None:
            return False
        key=str(jid)
        if folder is not None:
            label=material_status(folder)
        else:
            job=self.jobs.get(jid)
            if job is None:
                job=self.jobs.get(key)
            label=self._material_label(job)
        self._material_dirty=True
        if self.tree.exists(key):
            self.tree.set(key,"Resume",label)
        if jid in self._material_labels:
            self._material_labels[jid]=label
        elif key in self._material_labels:
            self._material_labels[key]=label
        return True

    def begin_material_batch(self):
        self._material_batch_depth=getattr(self,"_material_batch_depth",0)+1

    def end_material_batch(self):
        depth=max(0,getattr(self,"_material_batch_depth",0)-1)
        self._material_batch_depth=depth
        if depth==0 and (getattr(self,"_foreground_refresh_pending",False) or getattr(self,"_material_dirty",False)):
            self._foreground_refresh_pending=False
            self._schedule_deferred_material_refresh()

    def set_material_batch_active(self,active):
        if active:
            if not getattr(self,"_material_batch_depth",0):
                self._material_batch_depth=1
        else:
            self._material_batch_depth=0
            if getattr(self,"_foreground_refresh_pending",False) or getattr(self,"_material_dirty",False):
                self._foreground_refresh_pending=False
                self._schedule_deferred_material_refresh()

    def _schedule_deferred_material_refresh(self):
        if getattr(self,"_foreground_after_id",None) is not None:
            return
        try:
            self._foreground_after_id=self.after_idle(self._flush_window_foreground)
        except tk.TclError:
            self._foreground_after_id=None

    def _schedule_window_foreground(self,event):
        if event.widget is not self.winfo_toplevel():
            return
        if self._foreground_after_id is not None:
            return
        try:
            self._foreground_after_id=self.after_idle(self._flush_window_foreground)
        except tk.TclError:
            self._foreground_after_id=None

    def _flush_window_foreground(self):
        self._foreground_after_id=None
        self._on_window_foreground()

    def _on_window_foreground(self):
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return
        if getattr(self,"_material_batch_depth",0)>0:
            self._foreground_refresh_pending=True
            return
        self.refresh_materials()

    def _launch_folder(self,folder):
        try:
            os.startfile(str(folder))
        except Exception:
            self.refresh_materials()
            messagebox.showwarning(
                "Cannot open application folder",
                f"Folder unavailable. It may have moved or been deleted.\n{folder}",
                parent=self)
            return False
        self.footer.config(text=f"Opened application folder: {folder}")
        return True

    def _open_job_folder(self,job,warn_if_missing=True):
        folder=self._job_folder(job)
        if folder is None:
            self.refresh_materials()
            if warn_if_missing:
                messagebox.showwarning(
                    "Application folder not found",
                    "No application folder found. It may have moved or been deleted.\nExport again before opening.",
                    parent=self)
            else:
                self.footer.config(text="No documents exported for this job.")
            return False
        return self._launch_folder(folder)

    def _open_material_cell(self,jid):
        job=self.jobs.get(jid)
        if not job:
            return False
        try:
            shown=self.tree.set(jid,"Resume")
        except tk.TclError:
            shown=""
        return self._open_job_folder(job,warn_if_missing=(shown!=MATERIAL_NONE))

    def open_selected_folder(self):
        job=self.jobs.get(self.selected)
        if not job:
            self.footer.config(text="Select a job before opening its folder.")
            return False
        return self._open_job_folder(job)

    open_folder_for_selected=open_selected_folder

    def change_stage(self,*_):
        if not self.selected or self.busy or self.view!="active":
            return
        j=self.jobs.get(self.selected)
        if not j or j.get("deleted"):
            return
        try:
            if "grouped_ids" in j:
                self.db.stage_many(j["grouped_ids"],self.stage.get())
            else:
                self.db.stage(self.selected,self.stage.get())
        except (KeyError,ValueError,sqlite3.Error) as exc:
            return messagebox.showerror("Could not update status",str(exc),parent=self)
        self.reload()

    def acquire_description(self):
        if self.busy or self.view!="active":
            return
        j=self.jobs.get(self.selected)
        if j and not j.get("deleted"):
            existing=getattr(self,"_description_dialog",None)
            if _alive(existing):
                _present_window(existing)
                return
            self._description_dialog=None
            dialog=DescriptionDialog(self,j)
            self._description_dialog=dialog
            def forget_description():
                if getattr(self,"_description_dialog",None) is dialog:
                    self._description_dialog=None
            _bind_destroy_cleanup(dialog,forget_description)

    def add_post_link(self):
        jid=self.selected
        job=self.jobs.get(jid)
        if self.busy or not job or job.get("deleted"):
            return
        url=simpledialog.askstring("Link post",
            "Paste the LinkedIn, SEEK or Indeed URL for this job.\nA search URL with this job selected also works.",
            parent=self)
        if not url:
            return
        try:
            site,sid,canonical=parse_post(url)
            if not messagebox.askyesno("Confirm job match",
                    f'{job["title"]} · {job["company"]}\n\nLink {BRANDS[site]} Job {sid}?\n'
                    'Compare both pages. Only the link will be added. The description and stage will stay the same.',parent=self):
                return
            added=self.db.attach_post(jid,canonical)
        except (ValueError,sqlite3.Error) as exc:
            return messagebox.showwarning("Cannot link post",str(exc),parent=self)
        self.reload(jid)
        self.footer.config(text=f"{BRANDS[site]} Original post"+("Linked." if added else "Already linked."))

    def open_link(self):
        url=self.urls.get(self.links.get(),"")
        host=domain(url)
        if not host:
            return messagebox.showwarning("Link unavailable","Only valid HTTPS URLs are allowed.",parent=self)
        if messagebox.askyesno("Open external site",f"You are about to visit {host}\nCheck the domain before continuing.",parent=self):
            webbrowser.open_new_tab(url)

    def files(self):
        paths=filedialog.askopenfilenames(parent=self,title="Select job alert emails",filetypes=[("Email","*.eml")],
                                          initialdir=preferences.initial_dir(PREF_EML_DIR))
        if paths:
            preferences.set_value(PREF_EML_DIR,str(Path(paths[0]).parent))
        self.start(paths)

    def folder(self):
        path=filedialog.askdirectory(parent=self,title="Select email folder (no subfolders)",
                                     initialdir=preferences.initial_dir(PREF_MAIL_DIR))
        if path:
            preferences.set_value(PREF_MAIL_DIR,path)
            paths=list(Path(path).glob("*.eml"))
            if paths: self.start(paths)
            else: self.footer.config(text="No .eml files in this folder.")

    def start(self,paths):
        if not paths or self.busy: return
        self.run_import(f"Reading {len(paths)} emails locally…",lambda progress:import_files(paths,self.path))

    def fit(self):
        if self.busy or self.view!="active":
            return
        existing=getattr(self,"_fit_window",None)
        if _alive(existing):
            _present_fit_window(existing)
            return
        self._fit_window=None
        from fit_ui import FitWindow
        window=FitWindow(self)
        self._fit_window=window
        def forget_fit():
            if getattr(self,"_fit_window",None) is window:
                self._fit_window=None
        _bind_destroy_cleanup(window,forget_fit)

    def optimize(self):
        if self.busy or self.view!="active":
            return
        existing=getattr(self,"_optimize_window",None)
        if _alive(existing):
            _present_window(existing)
            return
        self._optimize_window=None
        from optimization_ui import OptimizeWindow
        window=OptimizeWindow(self)
        self._optimize_window=window
        def forget_optimize():
            if getattr(self,"_optimize_window",None) is window:
                self._optimize_window=None
        _bind_destroy_cleanup(window,forget_optimize)

    def fill_selected(self):
        if self.busy or self.view!="active":
            return
        progress=self._active_auto_jd_window()
        if progress is not None:
            _present_window(progress)
            return
        existing=getattr(self,"_batch_dialog",None)
        if _alive(existing):
            _present_window(existing)
            return
        ids=self.visible_checked_ids()
        if not ids:
            self.footer.config(text="Select jobs on the left to fill missing descriptions.")
            return
        from batch_ui import Batch
        window=Batch(self,selected_ids=ids).setup()
        self._track_batch_dialog(window)

    batch_selected=fill_selected
    complete_selected=fill_selected
    batch=fill_selected

    def refresh_selected(self):
        if self.busy or self.view!="active":
            return
        progress=self._active_auto_jd_window()
        if progress is not None:
            _present_window(progress)
            return
        existing=getattr(self,"_batch_dialog",None)
        if _alive(existing):
            _present_window(existing)
            return
        ids=self.visible_checked_ids()
        if not ids:
            self.footer.config(text="Select jobs on the left to refetch descriptions.")
            return
        if not self.linkedin_scope_allowed():
            self.footer.config(text="Switch to All sources or LinkedIn to refetch LinkedIn descriptions.")
            return
        from batch_ui import Batch
        window=Batch(self,selected_ids=ids,refresh=True).setup()
        self._track_batch_dialog(window)

    def _track_batch_dialog(self,window):
        if window is None:
            return
        self._batch_dialog=window
        def forget_batch():
            if getattr(self,"_batch_dialog",None) is window:
                self._batch_dialog=None
        _bind_destroy_cleanup(window,forget_batch)

    refresh_jd=refresh_selected
    refresh_batch=refresh_selected
    refetch_selected=refresh_selected
    refresh=refresh_selected

    def gmail(self):
        if self.busy:
            self.footer.config(text="Wait for email import or Gmail sync to finish before opening sync settings.")
            return
        existing=getattr(self,"_gmail_window",None)
        if _alive(existing):
            _present_window(existing)
            return
        self._gmail_window=None
        def saved_labels():
            try:
                values=json.loads(preferences.get(PREF_GMAIL_LABELS,"") or "[]")
            except (ValueError,TypeError):
                values=[]
            if not isinstance(values,list):
                values=[]
            return [v.strip() if isinstance(v,str) else "" for v in values]
        win=tk.Toplevel(self)
        win.title("Gmail Job alerts")
        win.transient(self.winfo_toplevel())
        self._gmail_window=win
        def forget_gmail():
            if getattr(self,"_gmail_window",None) is win:
                self._gmail_window=None
        _bind_destroy_cleanup(win,forget_gmail)
        panel=ttk.Frame(win,padding=20)
        panel.pack(fill="both",expand=True)
        def line(text):
            ttk.Label(panel,text=text,wraplength=510,justify="left").pack(anchor="w",pady=5)
        line("Gmail read-only access covers the whole mailbox. This sync queries the chosen labels only. It will not mark messages as read, send or delete mail.")
        line("Exact label name (case sensitive)")
        label=ttk.Entry(panel,width=48,font=FONT)
        saved=saved_labels()
        label.insert(0,saved[0] if saved and saved[0] else gmail_sync.DEFAULT_LABEL)
        label.pack(fill="x")
        extra_entries=[]
        for n in range(2):
            ttk.Label(panel,text=f"Extra label {n+1} (optional)").pack(anchor="w",pady=(8 if n==0 else 4,0))
            extra=ttk.Entry(panel,width=48,font=FONT)
            extra.insert(0,saved[n+1] if len(saved)>n+1 else "")
            extra.pack(fill="x")
            extra_entries.append(extra)
        options=ttk.Frame(panel)
        options.pack(anchor="w",pady=12)
        ttk.Label(options,text="Days to check  ").pack(side="left")
        days=combo(options,[7,1,30,90],6,lambda e:None)
        ttk.Label(options,text="  Message limit  ").pack(side="left")
        limit=combo(options,[100,25,500],7,lambda e:None)
        line("Enable the Gmail API in Google Cloud and download a desktop OAuth client JSON file. Choose the file and authorize in your browser. Windows encrypts the refresh credentials for this account.")
        state=tk.StringVar()
        def refresh():
            cached=gmail_sync.CACHE.exists()
            state.set("Authorized on this computer. Ready to sync." if cached else "Not connected. Choose a client JSON file.")
            sync.config(state="normal" if cached else "disabled")
            forget.config(state="normal" if cached else "disabled")
        def forget_auth():
            if messagebox.askyesno("Forget account","Remove local credentials only. Imported jobs remain. Revoke access separately in your Google account.",parent=win):
                try: gmail_sync.CACHE.unlink(missing_ok=True)
                except OSError: return messagebox.showerror("Cannot remove authorization","Check file permissions.",parent=win)
                refresh()
        def begin(new=False):
            target=label.get().strip()
            if not target: return messagebox.showwarning("Missing label","Enter the full label name.",parent=win)
            extras=[e.get().strip() for e in extra_entries]
            selected=[x for x in extras if x]
            path=None
            if new:
                path=filedialog.askopenfilename(parent=win,title="Select Google desktop client JSON",
                    filetypes=[("OAuth JSON","*.json")],initialdir=preferences.initial_dir(PREF_OAUTH_JSON))
                if not path: return
                preferences.set_value(PREF_OAUTH_JSON,str(Path(path).parent))
            preferences.set_value(PREF_GMAIL_LABELS,json.dumps([target,*extras],ensure_ascii=False))
            age,count=int(days.get()),int(limit.get())
            win.destroy()
            self.run_import("Complete Google authorization in your browser within 150 seconds…" if new else "Connecting to Gmail…",
                (lambda progress:gmail_sync.synchronize(self.path,target,age,count,path,progress,extra_labels=selected))
                if selected else
                lambda progress:gmail_sync.synchronize(self.path,target,age,count,path,progress))
        ttk.Label(panel,textvariable=state,foreground=TEAL).pack(anchor="w",pady=6)
        actions=ttk.Frame(panel)
        actions.pack(anchor="w")
        sync=button(actions,"Start sync",begin,True)
        button(actions,"Connect with JSON",lambda:begin(True))
        forget=button(actions,"Forget account",forget_auth)
        refresh()

    def run_import(self,message,operation):
        if self.busy: return
        self.busy=True
        self.display()
        self._update_quick_fill()
        for w in self.actions: w.config(state="disabled")
        self.footer.config(text=message)
        q=queue.Queue()
        def worker():
            try: q.put(operation(q.put))
            except gmail_sync.SyncError as e: q.put((str(e),[str(e)]))
            except Exception as e: q.put(("Import interrupted. Saved records were kept.",[type(e).__name__]))
        def poll():
            if q.empty():
                self.after(100,poll)
                return
            item=q.get()
            if isinstance(item,str):
                self.footer.config(text=item)
                self.after(100,poll)
                return
            msg,self.notes=item
            self.footer.config(text=msg+"  ·  See import report")
            self.busy=False
            for w in self.actions: w.config(state="normal")
            self.reload()
        threading.Thread(target=worker,daemon=True).start()
        self.after(100,poll)

    def report(self):
        existing=getattr(self,"_report_window",None)
        if _alive(existing):
            _present_window(existing)
            return
        self._report_window=None
        win=tk.Toplevel(self)
        win.title("Latest import report")
        self._report_window=win
        def forget_report():
            if getattr(self,"_report_window",None) is win:
                self._report_window=None
        _bind_destroy_cleanup(win,forget_report)
        box=ScrolledText(win,width=75,height=23,font=FONT,wrap="word")
        box.pack(fill="both",expand=True)
        put(box,"\n".join(self.notes))

    def editor(self,jid):
        if self.busy or self.view!="active":
            return
        if jid and jid not in self.jobs:
            return
        j=self.jobs.get(jid,{})
        if j.get("deleted"):
            return
        editors=getattr(self,"_editor_windows",None)
        if not isinstance(editors,dict):
            editors={}
            self._editor_windows=editors
        existing=editors.get(jid)
        if _alive(existing):
            _present_window(existing)
            return
        editors.pop(jid,None)
        original_jid=jid
        baseline=_job_snapshot(j)
        w=tk.Toplevel(self)
        w.title("Edit job" if j else "Add job")
        w.transient(self.winfo_toplevel())
        editors[original_jid]=w
        def forget_editor():
            if editors.get(original_jid) is w:
                editors.pop(original_jid,None)
        _bind_destroy_cleanup(w,forget_editor)
        form=ttk.Frame(w,padding=16)
        form.pack(fill="both",expand=True)
        form.columnconfigure(1,weight=1)
        entries={}
        for k,title in [("url","Original posting URL *"),("title","Job title *"),("company","Company"),
                        ("location","Location"),("company_address","Company address"),("apply_url","Application URL")]:
            if j and k=="url": continue
            i=len(entries)
            ttk.Label(form,text=title).grid(row=i,column=0,sticky="w",padx=(0,14))
            e=ttk.Entry(form,width=55,font=FONT)
            e.insert(0,j.get(k,""))
            e.grid(row=i,column=1,sticky="ew",pady=3)
            entries[k]=e
        ttk.Label(form,text="About the job").grid(row=6,column=0,sticky="w",pady=6)
        ttk.Label(form,text="Paste the full job description, including experience and work rights requirements").grid(row=6,column=1,sticky="w")
        body=ScrolledText(form,font=FONT,height=10,width=64,wrap="word")
        body.grid(row=7,column=0,columnspan=2,sticky="nsew")
        form.rowconfigure(7,weight=1)
        body.insert("1.0",j.get("jd",""))
        confirmed=tk.BooleanVar(value=j.get("jd_label")=="Confirmed")
        ttk.Checkbutton(form,text="Full description verified. Leave unchecked to save as an excerpt.",variable=confirmed).grid(row=8,column=0,columnspan=2,sticky="w",pady=10)
        def save():
            values={k:v.get() for k,v in entries.items()}
            values["jd"]=body.get("1.0","end-1c")
            if original_jid:
                detail=getattr(self.db,"detail",None)
                try:
                    current=detail(original_jid) if callable(detail) else self.jobs.get(original_jid)
                except (KeyError,sqlite3.Error):
                    current=None
                if not current or current.get("deleted"):
                    return messagebox.showerror(
                        "Save failed","Job deleted. Close this window and refresh the library.",
                        parent=w)
                if _job_snapshot(current)!=baseline:
                    return messagebox.showerror(
                        "Save failed","Another window updated this job. Changes not saved. Close, refresh and edit again.",
                        parent=w)
            try: saved=self.db.save(original_jid,values,confirmed.get(),values.get("url",""))
            except (ValueError,KeyError,sqlite3.Error) as e:
                return messagebox.showerror("Save failed",str(e),parent=w)
            w.destroy()
            self.reset()
            self.reload(original_jid if original_jid else saved)
            self.footer.config(text="Saved. Screening results updated.")
        ttk.Button(form,text="Save and rescreen",command=save).grid(row=9,column=1,sticky="e")

    def shutdown_block_reason(self,pdf_page=None):
        if getattr(self,"busy",False):
            return "Wait for the import to finish before closing."
        progress=self._active_auto_jd_window()
        if progress is not None:
            return "JD Pause automatic extraction or wait for it to finish before closing."
        optimize=getattr(self,"_optimize_window",None)
        if _alive(optimize) and (
                getattr(optimize,"busy",False) or getattr(optimize,"_confirming",False)):
            return "Stop optimization and wait for the current task to finish before exiting."
        fit=getattr(self,"_fit_window",None)
        if _alive(fit):
            preview=getattr(fit,"_preview",None)
            checker=getattr(fit,"_preview_alive",None)
            if callable(checker) and checker(preview):
                return "Finish or close all document generation windows before exiting."
            if _alive(getattr(fit,"_analysis_window",None)):
                return "DeepSeek Finish or cancel the job analysis before exiting."
        if pdf_page is not None:
            checker=getattr(pdf_page,"has_active_work",None)
            if callable(checker) and checker():
                return "Word Wait for PDF conversion or preview to finish before exiting."
        return ""

    def close(self,preflight=True,pdf_page=None):
        if getattr(self,"_closed",False):
            return
        if preflight:
            reason=self.shutdown_block_reason(pdf_page)
            if reason:
                if getattr(self,"busy",False):
                    return messagebox.showinfo("Importing","Wait for import to finish before closing.",parent=self)
                return messagebox.showinfo("Cannot close yet",reason,parent=self)
        self._closed=True
        try:
            root=self.winfo_toplevel()
        except (tk.TclError,AttributeError):
            root=None
            logging.warning("library close could not resolve root window")
        try:
            self.db.close()
        finally:
            if root is not None:
                try:
                    root.destroy()
                except (tk.TclError,AttributeError):
                    logging.warning("library close could not destroy root window")
