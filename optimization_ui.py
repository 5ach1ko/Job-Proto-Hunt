"""Batch optimization window for existing application materials."""

import queue
import threading
import tkinter as tk
from collections import deque
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText

import batch_materials
import material_optimization as backend
import preferences

KINDS = ("resume", "cover")
LABELS = {"resume": "Resume", "cover": "Cover letter"}
ENGLISH = {"resume": "Resume", "cover": "Cover Letter"}
MODELS = ("DeepSeek", "Codex")
PREF_KEYS = {
    "resume": "optimization_resume_rules_path",
    "cover": "optimization_cover_rules_path",
}
RULES_SUFFIXES = (".docx", ".txt", ".md")
POLL_MS = 40
INK, TEAL, BG, ERR = "#143247", "#007666", "#f2f6f7", "#b00020"
FONT = ("Segoe UI", 9)


def _btn(parent, text, command, primary=False):
    w = tk.Button(
        parent,
        text=text,
        command=command,
        font=FONT,
        bg=TEAL if primary else "white",
        fg="white" if primary else INK,
        activebackground="#c8e6e2",
        relief="flat",
        padx=8,
        pady=3,
        cursor="hand2",
    )
    w.pack(side="left", padx=(0, 4))
    return w


class OptimizeWindow(tk.Toplevel):
    def __init__(self, page):
        super().__init__(page)
        self.page = page
        page._optimize_window = self
        self.jobs, self._jobs, self.checked, self.available, self.available_errors = (
            [],
            {},
            set(),
            {},
            [],
        )
        self.busy = self._preparing = self._optimizing = self._stop = self._halted = self._close = (
            False
        )
        self._confirming = False
        self._gen, self._events, self._commands = 0, queue.Queue(), None
        self._tasks, self._skips, self.errors, self.success_paths = [], [], [], []
        (
            self._expected,
            self._row_status,
            self._row_results,
            self._index,
            self._live_skips,
        ) = {}, {}, {}, 0, 0
        self._active_kinds, self._active_rules = [], {}
        self._models = {kind: "DeepSeek" for kind in KINDS}
        self._keys, self._active_models = {}, []
        self._queues, self._active = {}, {}
        self._processed, self._halted_models = set(), set()
        self._worker_count, self._halted_tasks, self._stopped_tasks = 0, 0, 0
        self.title("Optimize")
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        self.geometry(f"{min(1040, max(700, sw - 40))}x{min(700, max(420, sh - 80))}")
        self.minsize(700, 420)
        self.transient(page.winfo_toplevel())
        self.model_var = tk.StringVar(value="DeepSeek")
        self.cover_model_var = tk.StringVar(value=self.model_var.get())
        self._cover_model_explicit = False
        self._syncing_cover_model = False
        self.model_var.trace_add("write", self._on_resume_model_changed)
        self.cover_model_var.trace_add("write", self._on_cover_model_changed)
        self.rules_vars = {
            kind: tk.StringVar(value=preferences.get(PREF_KEYS[kind], "").strip()) for kind in KINDS
        }
        self.enabled = {k: tk.BooleanVar(value=True) for k in KINDS}
        self.rules_entries, self.rules_buttons = {}, {}
        main = tk.Frame(self, bg=BG, padx=8, pady=6)
        main.pack(fill="both", expand=True)
        top = tk.Frame(main, bg=BG)
        top.pack(fill="x")
        row1 = tk.Frame(top, bg=BG)
        row1.pack(fill="x")
        self.kind_checks = {}
        self.refresh_button = _btn(row1, "Refresh", self.refresh)
        self.select_all_button = _btn(row1, "Select all", self.select_all)
        self.clear_button = _btn(row1, "Clear", self.clear_checks)
        self.checked_label = tk.Label(row1, text="0 jobs selected", bg=BG, fg=INK, font=FONT)
        self.checked_label.pack(side="left", padx=(8, 0))
        self.checked_count_label = self.checked_label
        rules_row = tk.Frame(top, bg=BG)
        rules_row.pack(fill="x", pady=(4, 0))
        rules_row.grid_columnconfigure(0, weight=1, uniform="rules")
        rules_row.grid_columnconfigure(1, weight=1, uniform="rules")
        for index, kind in enumerate(KINDS):
            frame = tk.LabelFrame(
                rules_row,
                text=f"{LABELS[kind]} {ENGLISH[kind]}",
                bg=BG,
                fg=INK,
                font=FONT,
                padx=4,
                pady=2,
            )
            frame.grid(
                row=0,
                column=index,
                sticky="nsew",
                padx=(0, 3) if index == 0 else (3, 0),
            )
            inner = tk.Frame(frame, bg=BG)
            inner.pack(fill="x")
            check = tk.Checkbutton(
                inner,
                text="Enable",
                variable=self.enabled[kind],
                command=self._update_controls,
                bg=BG,
                activebackground=BG,
                fg=INK,
                selectcolor="white",
                font=FONT,
            )
            check.pack(side="left", padx=(0, 4))
            self.kind_checks[kind] = check
            tk.Label(inner, text="Model", bg=BG, fg=INK, font=FONT).pack(
                side="left", padx=(0, 2)
            )
            combo = ttk.Combobox(
                inner,
                textvariable=self.model_var if kind == "resume" else self.cover_model_var,
                values=MODELS,
                state="readonly",
                width=9,
            )
            combo.pack(side="left", padx=(0, 4))
            if kind == "resume":
                self.model_combo = combo
            else:
                self.cover_model_combo = combo
                combo.bind("<<ComboboxSelected>>", self._on_cover_model_selected)
            button = _btn(inner, "Choose rules", lambda k=kind: self.choose_rules(k))
            button.pack_configure(side="right", padx=(4, 0))
            self.rules_buttons[kind] = button
            entry = ttk.Entry(inner, textvariable=self.rules_vars[kind], state="readonly", width=8)
            entry.pack(side="left", fill="x", expand=True, padx=(0, 4))
            self.after_idle(entry.xview_moveto, 1.0)
            self.rules_entries[kind] = entry
        action_row = tk.Frame(top, bg=BG)
        action_row.pack(fill="x", pady=(4, 0))
        self.batch_button = _btn(action_row, "Optimize selected", self.optimize_checked, True)
        self.single_button = _btn(action_row, "Optimize highlighted", self.optimize_highlighted, True)
        self.optimize_highlight_button = self.single_button
        self.stop_button = _btn(action_row, "Stop", self.stop)
        self.stop_button.configure(state="disabled")
        self.folder_button = _btn(action_row, "Open folder", self.open_folder)
        self.status = tk.Label(main, text="", bg=BG, fg=TEAL, font=FONT, anchor="w", justify="left")
        self.status.pack(side="bottom", fill="x", pady=(4, 0))
        self.log = ScrolledText(main, height=6, wrap="word", font=FONT, bg="white", fg=INK)
        self.log.pack(side="bottom", fill="x", pady=(4, 0))
        self.log.configure(state="disabled")
        table_frame = tk.Frame(main, bg=BG)
        table_frame.pack(fill="both", expand=True, pady=(4, 0))
        self._sort_kind = None
        self._sort_desc = False
        fields = ("Pick", "Job title", "Company", "Resume", "Cover letter", "Resume status", "Letter status", "JD", "Status")
        self.table = ttk.Treeview(table_frame, columns=fields, show="headings", selectmode="browse")
        widths = (34, 175, 120, 66, 66, 98, 110, 74, 190)
        for f, w in zip(fields, widths):
            self.table.heading(f, text=f)
            self.table.column(f, width=w, minwidth=28, anchor="w", stretch=(f in ("Job title", "Company")))
        self.table.heading("Pick", text="☐", command=self.toggle_all_visible)
        self.table.heading("Status", text="This run")
        for kind, col in self._opt_columns.items():
            self.table.heading(col, command=lambda k=kind: self._sort_by(k))
        ysb = ttk.Scrollbar(table_frame, orient="vertical", command=self.table.yview)
        ysb.pack(side="right", fill="y")
        xsb = ttk.Scrollbar(table_frame, orient="horizontal", command=self.table.xview)
        xsb.pack(side="bottom", fill="x")
        self.table.configure(yscrollcommand=ysb.set, xscrollcommand=xsb.set)
        self.table.pack(fill="both", expand=True)
        self.table.bind("<Button-1>", self._on_click)
        self.table.bind("<space>", self._on_space)
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.refresh()
        self._update_controls()

    def _reason(self, exc):
        return str(exc).strip() or type(exc).__name__

    def _title(self, job):
        return str(job.get("title") or "").strip() or "Untitled job"

    def _jd_status(self, job):
        return (
            "JD Missing"
            if not str(job.get("jd") or "").strip()
            else ("Confirmed" if job.get("jd_label") == "Confirmed" else "JD Pending")
        )

    def _info(self, task):
        job = task.job or {}
        company = str(job.get("company") or "").strip()
        kind = str(task.kind)
        return f"{self._title(job)}({LABELS.get(kind, kind)})" + (
            f" · {company}" if company else ""
        )

    def _jid(self, task):
        return (task.job or {}).get("job_id")

    def _picked_model(self):
        model = self.model_var.get()
        return model if model in MODELS else ""

    def _picked_cover_model(self):
        model = self.cover_model_var.get()
        return model if model in MODELS else ""

    def _on_resume_model_changed(self, *_):
        if self._cover_model_explicit:
            return
        value = self.model_var.get()
        if self.cover_model_var.get() == value:
            return
        self._syncing_cover_model = True
        try:
            self.cover_model_var.set(value)
        finally:
            self._syncing_cover_model = False

    def _on_cover_model_changed(self, *_):
        if self._syncing_cover_model:
            return
        self._cover_model_explicit = True

    def _on_cover_model_selected(self, *_):
        self._cover_model_explicit = True

    def _task_model(self, task):
        model = self._models.get(getattr(task, "kind", None), "")
        return model if model in MODELS else ""

    def _key_for(self, model):
        if model != "DeepSeek":
            return ""
        return self._keys.get("DeepSeek", "")

    def _models_line(self, kinds):
        chosen = [kind for kind in KINDS if kind in set(kinds)]
        if not chosen:
            return "Model: —"
        return "Model: " + "; ".join(
            f"{LABELS[kind]} {self._models.get(kind, '')}" for kind in chosen
        )

    def _execution_line(self, kinds):
        chosen = [kind for kind in KINDS if kind in set(kinds)]
        if not chosen:
            return "Mode: idle"
        if len(chosen) == 1:
            return f"Mode: sequential (only {LABELS[chosen[0]]})"
        models = {self._models.get(kind, "") for kind in chosen}
        if len(models) == 1:
            return "Sequential: one model, resumes before letters"
        return "Parallel: separate model queues"

    def _status(self, text, error=False):
        self.status.configure(text=str(text), fg=ERR if error else TEAL)

    def _error(self, text):
        self._status(text, True)
        self._log(text)

    def _log(self, text):
        self.log.configure(state="normal")
        self.log.insert("end", str(text) + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def _row_text(self, results):
        return " / ".join(f"{LABELS[kind]}{results[kind]}" for kind in KINDS if results.get(kind))

    def _set_row(self, jid, text, kind=None):
        if jid is None:
            return
        if kind in KINDS:
            results = self._row_results.setdefault(jid, {})
            results[kind] = text
            text = self._row_text(results)
        self._row_status[jid] = text
        if self.table.exists(jid):
            self.table.set(jid, "Status", text)

    def _update_controls(self):
        state = "disabled" if self.busy else "normal"
        for w in (
            self.refresh_button,
            self.select_all_button,
            self.clear_button,
            self.batch_button,
            self.single_button,
            self.folder_button,
        ):
            w.configure(state=state)
        for button in self.rules_buttons.values():
            button.configure(state=state)
        for check in self.kind_checks.values():
            check.configure(state=state)
        combo_state = "disabled" if self.busy else "readonly"
        self.model_combo.configure(state=combo_state)
        self.cover_model_combo.configure(state=combo_state)
        for entry in self.rules_entries.values():
            entry.configure(state="disabled" if self.busy else "readonly")
        self.stop_button.configure(state="normal" if self.busy and not self._stop else "disabled")

    def refresh(self):
        if self.busy:
            return
        jobs = self.page.jobs
        self.jobs, self._jobs = [], {}
        for jid in self.page.tree.get_children():
            job = jobs.get(jid)
            if job is None or job.get("deleted"):
                continue
            self._jobs[jid] = job
            self.jobs.append(job)
        visible = list(self._jobs)
        self.checked.intersection_update(visible)
        self._row_status = {j: v for j, v in self._row_status.items() if j in self._jobs}
        self._row_results = {j: v for j, v in self._row_results.items() if j in self._jobs}
        self._scan_all()
        keep = [j for j in self.table.selection() if j in self._jobs]
        self._render(visible, keep)
        for error in self.available_errors:
            self._log(error)
        if self.available_errors:
            self._status(
                f"Total {len(visible)} jobs, {len(self.available_errors)} scans failed. See log.",
                True,
            )
        else:
            self._status(f"Total {len(visible)} jobs. Select jobs and rules.")
        self._update_controls()

    _opt_columns = {"resume": "Resume status", "cover": "Letter status"}

    def _sort_by(self, kind):
        if self._sort_kind == kind:
            self._sort_desc = not self._sort_desc
        else:
            self._sort_kind = kind
            self._sort_desc = False
        self._apply_sort()
        self.table.yview_moveto(0)

    def _apply_sort(self):
        if self._sort_kind is None:
            return
        for kind, col in self._opt_columns.items():
            self.table.heading(col, text=col + (" ▼" if self._sort_desc else " ▲") if kind == self._sort_kind else col)
        children = self.table.get_children()

        def sort_key(jid):
            opt = self.optimized.get(jid)
            if opt is None:
                return (1, 0)
            has = 1 if self._sort_kind in opt else 0
            return (0, -has if self._sort_desc else has)

        for index, jid in enumerate(sorted(children, key=sort_key)):
            self.table.move(jid, "", index)

    def _scan_all(self):
        self.available = {}
        self.optimized = {}
        self.available_errors = []
        for jid in self._jobs:
            err = self._scan_one(jid)
            if err:
                self.available_errors.append(err)

    def _scan_one(self, jid):
        job = self._jobs[jid]
        try:
            self.available[jid], self.optimized[jid] = backend.scan_materials(job)
            return ""
        except Exception as exc:
            self.available[jid] = {}
            self.optimized[jid] = None
            return f"{self._title(job)}: Document scan failed: {self._reason(exc)}"

    def _opt_text(self, jid, kind):
        if self.optimized.get(jid) is None:
            return "Scan failed"
        if kind in self.optimized[jid]:
            return "Optimized"
        return "Not optimized"

    def _refresh_result(self, jid):
        if jid not in self._jobs or not self.table.exists(jid):
            return
        err = self._scan_one(jid)
        if err:
            self._log(err)
        for kind, col in self._opt_columns.items():
            self.table.set(jid, col, self._opt_text(jid, kind))

    def _render(self, visible, keep=None):
        self.table.delete(*self.table.get_children())
        for jid in visible:
            job, found = self._jobs[jid], self.available.get(jid, {})
            resume = "Original found" if "resume" in found else "Missing"
            cover = "Original found" if "cover" in found else "Missing"
            self.table.insert(
                "",
                "end",
                iid=jid,
                values=(
                    "☑" if jid in self.checked else "☐",
                    self._title(job),
                    str(job.get("company") or "").strip() or "—",
                    resume,
                    cover,
                    self._opt_text(jid, "resume"),
                    self._opt_text(jid, "cover"),
                    self._jd_status(job),
                    self._row_status.get(jid, ""),
                ),
            )
        valid = [j for j in keep if self.table.exists(j)] if keep else []
        if valid:
            self.table.selection_set(valid[0])
            self.table.focus(valid[0])
        self._apply_sort()
        self._update_heading()

    def _visible(self):
        return [j for j in self.table.get_children() if j in self._jobs]

    def _update_heading(self):
        rows = self._visible()
        self.table.heading("Pick", text="☑" if rows and all(j in self.checked for j in rows) else "☐")
        if hasattr(self, "checked_label"):
            self.checked_label.configure(text=f"Selected {len(self.checked)} jobs")

    def _on_click(self, event):
        if (
            self.table.identify_region(event.x, event.y) != "cell"
            or self.table.identify_column(event.x) != "#1"
        ):
            return None
        jid = self.table.identify_row(event.y)
        if jid:
            self.toggle_check(jid)
        return "break"

    def _on_space(self, event=None):
        selection = self.table.selection()
        if len(selection) == 1:
            self.toggle_check(selection[0])
        return "break"

    def toggle_check(self, jid):
        if self.busy or jid not in self._jobs or not self.table.exists(jid):
            return
        self.checked.symmetric_difference_update({jid})
        self._refresh((jid,))

    def select_all(self):
        if self.busy:
            return
        rows = self._visible()
        self.checked.update(rows)
        self._refresh(rows)

    select_all_visible = select_all

    def clear_checks(self):
        if self.busy:
            return
        rows = self._visible()
        self.checked.clear()
        self._refresh(rows)

    clear_all = clear_selection = clear = clear_checks

    def toggle_all_visible(self):
        if self.busy:
            return
        rows = self._visible()
        if rows and all(j in self.checked for j in rows):
            self.checked.difference_update(rows)
        else:
            self.checked.update(rows)
        self._refresh(rows)

    toggle_all = toggle_all_visible

    def _refresh(self, rows=None):
        for jid in self._visible() if rows is None else rows:
            if self.table.exists(jid):
                self.table.set(jid, "Pick", "☑" if jid in self.checked else "☐")
        self._update_heading()
        self._update_controls()

    def _rules_options(self, kind):
        options = {}
        saved = self.rules_vars[kind].get().strip() or preferences.get(PREF_KEYS[kind], "").strip()
        if not saved:
            return options
        path = Path(saved).expanduser()
        options["initialfile"] = path.name
        initial = preferences.initial_dir(PREF_KEYS[kind])
        if not initial and path.parent.is_dir():
            initial = str(path.parent)
        if initial:
            options["initialdir"] = initial
        return options

    def choose_rules(self, kind):
        if self.busy:
            return
        opts = dict(
            parent=self,
            title=f"Choose {LABELS[kind]} Optimization rules (DOCX/TXT/MD)",
            filetypes=[
                ("Optimization rules DOCX", "*.docx"),
                ("Text rules TXT/MD", "*.txt *.md"),
                ("All files", "*.*"),
            ],
        )
        opts.update(self._rules_options(kind))
        path = filedialog.askopenfilename(**opts)
        if not path:
            return
        chosen = Path(path).expanduser()
        if chosen.suffix.lower() not in RULES_SUFFIXES:
            msg = f"Choose a DOCX, TXT or MD file for {LABELS[kind]} optimization rules."
            messagebox.showwarning(f"{LABELS[kind]} Optimization rules format", msg, parent=self)
            self._error(msg)
            return
        self.rules_vars[kind].set(str(chosen))
        self.rules_entries[kind].xview_moveto(1.0)
        if not preferences.set_value(PREF_KEYS[kind], str(chosen)):
            self._error(f"Save {LABELS[kind]} optimization rule path failed.")
            return
        self._status(f"Selected {LABELS[kind]} optimization rules: {chosen.name}")
        self._log(f"Selected {LABELS[kind]} optimization rules: {chosen}")

    def open_folder(self):
        selection = list(self.table.selection())
        if len(selection) != 1:
            self._error("Highlight a job before opening its folder.")
            return
        job = self.page.jobs.get(selection[0])
        if not job:
            self._error("Job no longer in library.")
            return
        try:
            opened = self.page._open_job_folder(job)
        except Exception as exc:
            self._error("Cannot open folder: " + self._reason(exc))
            return
        if not opened:
            self._error(f"Cannot open folder: {self._title(job)}")
            return
        self._status(f"Opened folder: {self._title(job)}")
        self._log(f"Opened folder: {self._title(job)}")

    open_selected_folder = open_folder

    def _targets(self, batch):
        if self.page.view != "active":
            self._error("Switch to the jobs view to optimize.")
            return None
        if batch:
            ids = [j for j in self._visible() if j in self.checked]
            if not ids:
                messagebox.showwarning("No jobs checked", "Check jobs to optimize first.", parent=self)
                return None
            return ids
        selection = list(self.table.selection())
        if len(selection) != 1 or selection[0] not in self._jobs:
            messagebox.showwarning("No highlighted job", "Highlight a job in the table.", parent=self)
            return None
        return [selection[0]]

    def optimize_checked(self):
        return self._start(True)

    def optimize_highlighted(self):
        return self._start(False)

    batch = optimize_checked
    optimize_single = optimize_highlighted

    def _start(self, batch):
        if self.busy:
            return
        resume_model = self._picked_model()
        cover_model = self._picked_cover_model()
        if resume_model not in MODELS or cover_model not in MODELS:
            msg = "Select DeepSeek or Codex."
            messagebox.showwarning("Invalid model", msg, parent=self)
            self._error(msg)
            return
        ids = self._targets(batch)
        if ids is None:
            return
        kinds = [k for k in KINDS if self.enabled[k].get()]
        if not kinds:
            msg = "Select Resume or Cover letter."
            messagebox.showwarning("No documents selected", msg, parent=self)
            self._error(msg)
            return
        frozen_rules = {kind: self.rules_vars[kind].get().strip() for kind in kinds}
        frozen_models = {"resume": resume_model, "cover": cover_model}
        jobs = self.page.jobs
        target_jobs = []
        self._expected = {}
        for jid in ids:
            live = jobs.get(jid)
            if live is None or live.get("deleted"):
                self._error("Job no longer in library. Refresh and retry.")
                return
            target_jobs.append(dict(live))
            self._expected[jid] = {
                "jd_label": live.get("jd_label"),
                "jd": str(live.get("jd") or ""),
                "title": live.get("title") or "",
                "company": live.get("company") or "",
            }
        self._tasks, self._skips, self.errors, self.success_paths = [], [], [], []
        self._live_skips, self._row_status, self._row_results = 0, {}, {}
        self._render(self._visible(), keep=self.table.selection())
        self.busy = self._preparing = True
        self._optimizing = self._stop = self._halted = self._close = False
        self._active_kinds = list(kinds)
        self._active_rules = {kind: str(path) for kind, path in frozen_rules.items()}
        self._models = dict(frozen_models)
        self._keys = {}
        self._active_models = []
        self._queues, self._active, self._processed = {}, {}, set()
        self._halted_models = set()
        self._worker_count = 0
        self._halted_tasks = self._stopped_tasks = 0
        self._index = 0
        self._commands = None
        self._gen += 1
        gen = self._gen
        self._update_controls()
        self._status(f"Preparing originals and rules for {len(target_jobs)} jobs…")
        rules_desc = "; ".join(f"{LABELS[kind]} Rules {frozen_rules[kind]}" for kind in kinds)
        if len(kinds) == 1:
            models_desc = frozen_models[kinds[0]]
        elif frozen_models["resume"] == frozen_models["cover"]:
            models_desc = frozen_models["resume"]
        else:
            models_desc = (
                f"Resume {frozen_models['resume']}; Cover letter {frozen_models['cover']}"
            )
        self._log(
            f"Preparing with model {models_desc}, Job {len(target_jobs)}, "
            f"Documents {', '.join(LABELS[k] for k in kinds)}, {rules_desc}"
        )
        events = self._events

        def prepare_worker():
            try:
                tasks, skips = backend.prepare(target_jobs, list(kinds), dict(frozen_rules))
            except Exception as exc:
                events.put(("prepare_error", gen, exc))
            else:
                events.put(("prepared", gen, tasks, skips))

        try:
            threading.Thread(target=prepare_worker, daemon=True).start()
        except Exception as exc:
            self.busy = self._preparing = False
            self._update_controls()
            self._error("Preparation failed: " + self._reason(exc))
            if self._close:
                self.destroy()
            return
        self.after(POLL_MS, self._poll)

    def _counts(self):
        return (
            sum(1 for t in self._tasks if t.kind == "resume"),
            sum(1 for t in self._tasks if t.kind == "cover"),
        )

    def _privacy(self):
        models = [m for m in MODELS if m in set(self._active_models)]
        if not models:
            fallback = []
            kinds = self._active_kinds or [
                kind for kind in KINDS if kind in self._active_rules
            ]
            for kind in kinds or KINDS:
                model = self._models.get(kind, "")
                if model in MODELS and model not in fallback:
                    fallback.append(model)
            models = [m for m in MODELS if m in fallback]
        lines = [
            "Privacy and cost: the selected model receives originals, rules and descriptions, including job titles, companies and any personal details."
        ]
        if "DeepSeek" in models:
            lines.append("DeepSeek: DeepSeek API charges may apply.")
        if "Codex" in models:
            lines.append("Codex: Only documents, rules and descriptions assigned to Codex use your ChatGPT allowance.")
        return "\n".join(lines)

    def _log_summary(self):
        resume, cover = self._counts()
        kinds = ", ".join(LABELS.get(k, k) for k in self._active_kinds)
        shown_kinds = self._active_kinds or [
            kind for kind in KINDS if kind in self._active_rules
        ]
        lines = [
            self._models_line(shown_kinds),
            f"Documents: {kinds}",
        ]
        for kind in self._active_kinds:
            lines.append(f"{LABELS[kind]} optimization rules: {self._active_rules.get(kind, '')}")
        lines.extend(
            [
                f"Tasks: {len(self._tasks)} files (resumes: {resume}, Cover letter {cover}); Skipped during setup: {len(self._skips)} items.",
                self._execution_line(self._active_kinds),
                f"Estimated calls: {len(self._tasks)} files × 1 times = {len(self._tasks)} calls.",
            ]
        )
        if self._tasks:
            lines.extend(["", "Files to send for optimization:"])
            for task in self._tasks:
                lines.extend([f"· {self._info(task)}", f"  Original: {task.source}"])
        if self._skips:
            lines.extend(["", "Skipped before sending:"])
            lines.extend("· " + str(item) for item in self._skips)
        lines.extend(
            ["", self._privacy(), "No calls until confirmation. No automatic retries or fallback."]
        )
        self._log("\n".join(lines))

    def _rule_filenames(self):
        resume, cover = self._counts()
        counts = {"resume": resume, "cover": cover}
        parts = []
        for kind in self._active_kinds:
            if counts.get(kind, 0) <= 0:
                continue
            raw = self._active_rules.get(kind, "")
            name = Path(raw).name if raw else ""
            if name:
                parts.append(f"{LABELS[kind]} {name}")
        return ", ".join(parts)

    def _dialog_summary(self):
        resume, cover = self._counts()
        rule_names = self._rule_filenames() or "—"
        if len(rule_names) > 120:
            rule_names = rule_names[:119] + "…"
        lines = [
            f"{len(self._tasks)} files: resumes {resume}, letters {cover}. Skipped during setup: {len(self._skips)} items.",
            self._models_line(self._active_kinds),
            f"{self._execution_line(self._active_kinds)}; Estimated calls: {len(self._tasks)} (one per file).",
            f"Rules: {rule_names}.",
            self._privacy(),
            "Confirm before sending. No retries or fallback. Quota or sign-in errors stop only the affected model.",
        ]
        return "\n".join(
            lines
        )

    def _poll(self):
        if not self.busy:
            return
        while True:
            try:
                event = self._events.get_nowait()
            except queue.Empty:
                break
            if event[1] != self._gen:
                continue
            kind = event[0]
            if kind == "prepare_error":
                self.busy = self._preparing = False
                self._update_controls()
                self._error("Preparation failed: " + self._reason(event[2]))
                if self._close:
                    self.destroy()
                return
            if kind == "prepared":
                self._handle_prepared(event[2], event[3])
            elif kind == "ok":
                self._handle_result(True, event[2], event[3], event[4])
            elif kind == "error":
                self._handle_result(False, event[2], event[3], event[4])
            if not self.busy:
                return
        if self.busy:
            self.after(POLL_MS, self._poll)

    def _handle_prepared(self, tasks, skips):
        self._tasks = list(tasks or [])
        self._skips = [str(item) for item in (skips or [])]
        planned = {getattr(task, "kind", None) for task in self._tasks}
        self._active_kinds = [kind for kind in KINDS if kind in planned]
        if any(self._task_model(task) not in MODELS for task in self._tasks):
            self.busy = self._preparing = self._optimizing = False
            self._keys = {}
            self._update_controls()
            self._error("Invalid model. Calls blocked.")
            if self._close:
                self.destroy()
            return
        self._active_models = [
            model
            for model in MODELS
            if any(self._task_model(task) == model for task in self._tasks)
        ]
        self._preparing = False
        self._log_summary()
        self._status(f"Ready: {len(self._tasks)} files, skipped {len(self._skips)} items. Awaiting confirmation.")
        if self._close:
            self.busy = False
            self._update_controls()
            self.destroy()
            return
        if self._stop:
            self._finish("Stopped. No calls made.")
            return
        if not self._tasks:
            self.busy = False
            self._update_controls()
            self._status(
                f"Nothing to optimize. No calls made. Skipped {len(self._skips)} items. See log.", True
            )
            self._log(f"No eligible files. No calls made. Skipped {len(self._skips)} items.")
            self._render(self._visible(), keep=self.table.selection())
            if self._close:
                self.destroy()
            return
        self.update_idletasks()
        self._confirming = True
        try:
            confirmed = messagebox.askokcancel(
                "Confirm optimization", self._dialog_summary(), parent=self
            )
        finally:
            self._confirming = False
        if not confirmed:
            self.busy = False
            self._update_controls()
            self._status("Cancelled. No calls made or documents changed.")
            self._log("Cancelled. No calls made.")
            if self._close:
                self.destroy()
            return
        if self._stop:
            self._finish("Stopped. No calls made.")
            return
        key = ""
        if "DeepSeek" in self._active_models:
            try:
                raw = self.page.model_key()
            except Exception as exc:
                self.busy = self._preparing = self._optimizing = False
                self._keys = {}
                self._update_controls()
                self._error("Cannot read DeepSeek key: " + self._reason(exc))
                if self._close:
                    self.destroy()
                return
            key = raw.strip() if isinstance(raw, str) else ""
            if not key:
                self.busy = self._preparing = self._optimizing = False
                self._keys = {}
                self._update_controls()
                self._error("Enter a DeepSeek key under Models & location.")
                if self._close:
                    self.destroy()
                return
        self._keys = {
            model: (key if model == "DeepSeek" else "")
            for model in self._active_models
        }
        self._optimizing = True
        self._index = 0
        self._active = {}
        self._processed = set()
        self._halted_models = set()
        self._queues = self._build_queues()
        self._commands = queue.Queue()
        self._worker_count = 0
        try:
            self._start_worker(self._gen)
        except Exception as exc:
            self.busy = self._preparing = self._optimizing = False
            self._keys = {}
            self._active = {}
            commands, self._commands = self._commands, None
            if commands is not None:
                for _ in range(max(1, self._worker_count)):
                    commands.put(None)
            self._worker_count = 0
            self._update_controls()
            self._error("Cannot start optimization: " + self._reason(exc))
            if self._close:
                self.destroy()
            return
        self._update_controls()
        self._dispatch_next()

    def _build_queues(self):
        ordered = sorted(
            range(len(self._tasks)),
            key=lambda index: (
                0 if getattr(self._tasks[index], "kind", None) == "resume" else 1,
                index,
            ),
        )
        queues = {}
        for index in ordered:
            model = self._task_model(self._tasks[index])
            queues.setdefault(model, deque()).append(index)
        return queues

    def _start_worker(self, gen):
        commands, events = self._commands, self._events

        def work():
            while True:
                item = commands.get()
                if item is None:
                    return
                index, task, model, key = item
                try:
                    path = backend.optimize(task, model, key)
                except Exception as exc:
                    events.put(("error", gen, index, task, exc))
                else:
                    events.put(("ok", gen, index, task, path))

        count = max(1, len(self._active_models))
        self._worker_count = 0
        for _ in range(count):
            try:
                thread = threading.Thread(target=work, daemon=True)
                thread.start()
            except Exception:
                for _ in range(self._worker_count):
                    commands.put(None)
                self._worker_count = 0
                raise
            self._worker_count += 1

    def _live_check(self, task):
        job = task.job or {}
        jid = job.get("job_id")
        if jid is None:
            return False, "Missing job ID"
        live = self.page.jobs.get(jid)
        if live is None or live.get("deleted"):
            return False, "Job deleted or no longer listed"
        expected = self._expected.get(jid)
        if expected is None:
            expected = {
                "jd_label": job.get("jd_label"),
                "jd": str(job.get("jd") or ""),
                "title": job.get("title") or "",
                "company": job.get("company") or "",
            }
        if expected.get("jd_label") != "Confirmed":
            return False, "Description unconfirmed at setup"
        if not expected.get("jd", "").strip():
            return False, "Missing description"
        if live.get("jd_label") != "Confirmed":
            return False, "Description no longer confirmed"
        if str(live.get("jd") or "") != expected["jd"]:
            return False, "Description changed. Refresh and prepare again"
        if (live.get("title") or "") != expected["title"]:
            return False, "Title changed. Refresh and prepare again"
        if (live.get("company") or "") != expected["company"]:
            return False, "Company changed. Refresh and prepare again"
        return True, ""

    def _dispatch_next(self):
        if not self.busy or not self._optimizing:
            return
        for model in list(self._queues):
            if self._stop:
                break
            if model in self._halted_models or model in self._active:
                continue
            queue = self._queues[model]
            while queue:
                if self._stop or model in self._halted_models:
                    break
                index = queue.popleft()
                self._index += 1
                task = self._tasks[index]
                ok, reason = self._live_check(task)
                jid = self._jid(task)
                if not ok:
                    self._processed.add(index)
                    msg = f"{self._info(task)}: {reason}"
                    self._live_skips += 1
                    self._set_row(jid, "Skip", task.kind)
                    self._log("Skipped: " + msg)
                    self._status(f"Skip {self._info(task)}: {reason}", True)
                    continue
                self._active[model] = (index, task)
                self._set_row(jid, "Optimizing", task.kind)
                self._status(
                    f"Optimizing {self._index}/{len(self._tasks)}: {self._info(task)}"
                )
                self._commands.put((index, task, model, self._key_for(model)))
                self._update_controls()
                break
        if self._active:
            return
        if self._stop:
            self._finish("Stopping after this file. No further requests.")
            return
        if self._halted_models:
            self._finish("Quota or login error. Affected model stopped.")
            return
        self._finish("All tasks processed.")

    def _handle_result(self, ok, index, task, value):
        model = self._task_model(task)
        self._active.pop(model, None)
        self._processed.add(index)
        jid = self._jid(task)
        self._refresh_result(jid)
        if ok:
            path = str(Path(value))
            self.success_paths.append(path)
            self._set_row(jid, "Succeeded", task.kind)
            self._log(f"Succeeded: {self._info(task)} → {path}")
            self._status(f"Succeeded: {self._info(task)}")
        else:
            message = self._reason(value)
            self.errors.append(f"{self._info(task)}: {message}")
            self._set_row(jid, "Failed", task.kind)
            self._log(f"Failed: {self._info(task)}: {message}")
            self._status(f"Failed: {self._info(task)}: {message}", True)
            if batch_materials._is_quota_error(value):
                self._halted = True
                if model in MODELS:
                    self._halted_models.add(model)
                self._log(
                    f"Quota or authentication error. Stopped only {model or 'this model'})."
                )
        self._dispatch_next()

    def _finish(self, reason):
        self.busy = self._preparing = self._optimizing = self._confirming = False
        self._keys = {}
        self._active = {}
        commands, self._commands = self._commands, None
        if commands is not None:
            for _ in range(max(1, self._worker_count)):
                commands.put(None)
        self._worker_count = 0
        self._apply_sort()
        self._update_controls()
        remaining = [
            index
            for index in range(len(self._tasks))
            if index not in self._processed
        ]
        halted = sum(
            1
            for index in remaining
            if self._task_model(self._tasks[index]) in self._halted_models
        )
        stopped = len(remaining) - halted
        self._halted_tasks, self._stopped_tasks = halted, stopped
        skipped = len(self._skips) + self._live_skips
        extra = ""
        if halted:
            extra += f" Quota/authentication stop {halted} items."
        if stopped:
            extra += f" Stopped before sending {stopped} items."
        self._status(
            f"{reason} Succeeded {len(self.success_paths)}, Failed {len(self.errors)}, "
            f"Skip {skipped}.{extra}",
            bool(self.errors),
        )
        lines = [
            reason,
            f"Succeeded {len(self.success_paths)} files, failed: {len(self.errors)} items, "
            f"Skip {skipped} items (setup: {len(self._skips)} items, "
            f"recheck: {self._live_skips} items).",
        ]
        if halted or stopped:
            parts = []
            if halted:
                parts.append(f"Quota/authentication stop {halted} items")
            if stopped:
                parts.append(f"Stopped before sending {stopped} items")
            lines.append(", ".join(parts) + ".")
        if self.success_paths:
            lines.extend(["Saved files: ", *("· " + path for path in self.success_paths)])
        if self.errors:
            lines.extend(["Error: ", *("· " + error for error in self.errors)])
        if self._skips:
            lines.extend(["Skipped during setup: ", *("· " + skip for skip in self._skips)])
        self._log("\n".join(lines))
        if self._close:
            self.destroy()

    def stop(self):
        if not self.busy or self._stop:
            return
        self._stop = True
        self.stop_button.configure(state="disabled")
        self._status("Stopping after this file. No new files will start.", True)
        self._log("Stopping after this file as requested.")
        if self._optimizing and not self._active:
            self._dispatch_next()

    def close(self):
        if self.busy:
            if self._close:
                return
            self._close = self._stop = True
            self.stop_button.configure(state="disabled")
            self._status("Waiting for the current task before closing…", True)
            if self._optimizing and not self._active:
                self._dispatch_next()
            return
        self.destroy()
