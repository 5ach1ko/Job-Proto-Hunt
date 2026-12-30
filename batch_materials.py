"""Serial batch queue for reviewing, verifying and exporting application materials."""
from pathlib import Path
import copy
import importlib
import logging
import queue
import shutil
import tempfile
import threading
import time
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from tkinter.scrolledtext import ScrolledText

import core
import job_fit
import preferences
import resume_draft
from application_ui import (
    ApplicationWindow,
    COVER_RULES_PREF,
    DEFAULT_MODEL,
    DEFAULT_OUTPUT_DIR,
    DEFAULT_RULES,
    MODEL_CHOICES,
    OUTPUT_PREF,
    RULES_PREF,
    _application_jd,
    _set_text,
    contact_status,
    generate_with_model,
    material_name,
    model_cost_text,
    normalize_kind,
    rules_preference,
    verification_items_for,
)

try:
    import application_export
except ImportError:
    application_export = None


logger = logging.getLogger(__name__)

_WARN_POLL_EVENT = "batch_materials: unexpected exception while handling a poll event"
_WARN_POLL_DONE = "batch_materials: unexpected exception while handling a poll done event"
_WARN_FORCE_FINISH = "batch_materials: unexpected exception while recovering the batch window after done"
_WARN_NOTIFY = "batch_materials: unexpected exception while notifying materials refresh"
_WARN_PAGE_BATCH = "batch_materials: unexpected exception while updating page batch state"
_WARN_POLL_SCHEDULE = "batch_materials: unexpected exception while scheduling batch poll"
_WARN_SALVAGE_PATH = "batch_materials: invalid export path while salvaging poll success event"
_WARN_PAIR_DONE = "batch_materials: unexpected exception while notifying paired batch completion"
_WARN_PAIR_CLOSE = "batch_materials: unexpected exception while notifying paired batch close"

_POLL_EVENT_ERROR_TEXT = (
    "Batch update failed. Logged and not counted as successful. "
    "Review failed jobs manually. No automatic retry or duplicate charge."
)
_POLL_DONE_ERROR_TEXT = (
    "Batch update and cleanup failed. Affected events were logged and excluded. "
    "Check results manually. No automatic retries or charges."
)
_NOTIFY_ERROR_TEXT = (
    "Could not refresh documents. Diagnostics saved. "
    "Drafts and exports were kept and counted. No extra calls or charges."
)


_QUOTA_ERROR_HINTS = (
    "Balance",
    "Allowance",
    "Quota",
    "Overdue",
    "quota",
    "insufficient",
    "balance",
    "usage limit",
    "usage_limit",
    "credit",
    "rate limit",
    "too many requests",
    "Rate limit",
)

_AUTH_ERROR_HINTS = (
    "Not signed in",
    "Signed out",
    "Session expired",
    "Invalid login",
    "Sign-in expired",
    "Login expired",
    "Session invalid",
    "Invalid key",
    "Incorrect key",
    "session missing or expired",
    "sign-in required",
    "sign-in check failed",
    "invalid or revoked key",
    "403",
    "Authentication failed",
    "Authentication expired",
    "Authorization failed",
    "Unauthorized",
    "401",
    "unauthorized",
    "invalid api key",
    "invalid_api_key",
    "authentication",
)


def _is_quota_error(message):
    text = str(message or "").casefold()
    return any(
        hint.casefold() in text for hint in _QUOTA_ERROR_HINTS + _AUTH_ERROR_HINTS
    )


def _is_auth_error(message):
    text = str(message or "").casefold()
    return any(hint.casefold() in text for hint in _AUTH_ERROR_HINTS)


def _fatal_error_label(message):
    return "Sign-in/authentication error" if _is_auth_error(message) else "Balance/quota error"


def _job_source(job):
    for key in ("source_url", "apply_url", "url"):
        value = job.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    sources = job.get("sources")
    if isinstance(sources, list):
        for item in sources:
            if not isinstance(item, dict):
                continue
            for key in ("source_url", "apply_url", "url"):
                value = item.get(key)
                if isinstance(value, str) and value.strip():
                    return value.strip()
    jid = job.get("job_id")
    return f"Job library {jid}" if jid else "Unknown source"


def _job_title(job):
    return str(job.get("title") or "Untitled job")


def _job_company(job):
    return str(job.get("company") or "Unknown company")


def _skipped_edit_info(draft):
    if not isinstance(draft, dict):
        return 0, ""
    count = draft.get("skipped_edit_count", 0)
    if not isinstance(count, int) or isinstance(count, bool) or count < 0:
        count = 0
    reasons = draft.get("skipped_edit_reasons", "")
    if not isinstance(reasons, str):
        reasons = ""
    return count, reasons


_VERIFICATION_WARNING = "Automatic verification failed. Review all claims manually"


def _verification_items(draft, resume):
    try:
        _skills, _numbers, _percentages, items = verification_items_for(
            draft, resume
        )
        return list(items) if isinstance(items, (list, tuple)) else []
    except Exception:
        return [_VERIFICATION_WARNING]


class BatchWindow(tk.Toplevel):
    def __init__(
        self, owner, jids, jobs, source, resume, rules_path=None, kind=None, model=None, *, calls=1
    ):
        resume_draft._validate_calls(calls)
        self.calls = calls
        self.owner = owner
        self.kind = normalize_kind(kind)
        self.pair = None
        self._pair_locked = False
        self._pair_closing = False
        self._skip_close_prompt = False
        self._pair_export_lock = None
        self.page = getattr(owner, "page", None)
        if self.page is None:
            raise ValueError("Open batch preview from resume matching.")
        self._temp = None
        self._temp_dir = None
        self.closed = False
        self.busy = False
        self.started = False
        self.stop_requested = False
        self.exporting = False
        self.success_count = 0
        self.fatal_stop = False
        self.fatal_message = ""
        self.last_error = ""
        self.events = queue.Queue()
        self._review_windows = {}
        self.rules_text = ""
        self.rules_error = ""
        self.rules_source_text = ""
        self.rules_path = DEFAULT_RULES
        self.retry_visible_jids = []
        self.contact_hits = 0
        self.output_dir = None
        self._retry_confirming = False
        self.retry_mode = False
        self._active_jids = []
        self._temp_lock = threading.Lock()
        self._worker_alive = False
        self._worker_thread = None
        self._cleanup_pending = False
        self._page_batch_started = False
        self._poll_event_failures = 0
        self._poll_error_text = ""
        self._notify_failures = 0
        self._notify_error_text = ""

        self.jids = list(jids)
        self._active_jids = list(self.jids)
        self.job_snapshots = [copy.deepcopy(job) for job in jobs]
        if not self.jids or len(self.jids) != len(self.job_snapshots):
            raise ValueError(
                f"Select at least one job before generating {self._material_name()}."
            )
        if len(set(self.jids)) != len(self.jids):
            raise ValueError("Duplicate jobs selected. Select again.")
        if not isinstance(resume, str) or not resume.strip():
            raise ValueError(
                f"{self._source_label()} Cannot generate from empty text."
            )
        self.resume = resume
        try:
            self.resume_source = Path(source).expanduser()
        except (OSError, RuntimeError, ValueError):
            if self.kind == "cover":
                message = "Select a valid DOCX cover letter template."
            else:
                message = "Select a valid DOCX resume."
            raise ValueError(message) from None
        if self.resume_source.suffix.lower() != ".docx":
            raise ValueError(
                f"Batch generation {self._material_name()} Only supports DOCX "
                f"{self._source_label()}."
            )

        self.records = {}
        self.rows = {}
        for jid, job in zip(self.jids, self.job_snapshots):
            if not isinstance(job, dict):
                raise ValueError("Invalid job data.")
            original_jid = job.get("job_id")
            if (
                original_jid not in (None, "")
                and str(original_jid) != str(jid)
            ):
                raise ValueError("Job ID mismatch. Select again.")
            job["job_id"] = jid
            if job.get("deleted"):
                raise ValueError(
                    f"Job {_job_title(job)} was deleted. "
                    f"Cannot generate a batch {self._material_name()}."
                )
            if job.get("jd_label") != "Confirmed":
                raise ValueError(
                    f"Job {_job_title(job)} does not have a confirmed description. "
                    f"Cannot generate a batch {self._material_name()}."
                )
            if job.get("stage") != "Not applied":
                raise ValueError(
                    f"Job {_job_title(job)} is not at the Not applied stage. "
                    f"Cannot generate a batch {self._material_name()}."
                )
            if not str(job.get("jd") or "").strip():
                raise ValueError(f"Job {_job_title(job)}JD is empty. Cannot generate.")
            self.rows[jid] = {"job": job}
            self.records[jid] = {
                "jid": jid,
                "job": job,
                "jd_snapshot": _application_jd(job),
                "jd_body": str(job.get("jd") or ""),
                "status": "Queued",
                "draft": None,
                "error": "",
                "needs_verification": False,
                "verification_items": [],
                "export_path": None,
                "export_error": "",
                "skipped_edit_count": 0,
                "skipped_edit_reasons": "",
            }

        self._temp = tempfile.TemporaryDirectory(prefix="job-batch-")
        self._temp_dir = Path(self._temp.name)
        self.snapshot_path = self._temp_dir / "resume-snapshot.docx"
        self.rules_snapshot_path = self._temp_dir / "rules.md"
        try:
            if not self.resume_source.is_file():
                raise OSError
            shutil.copyfile(self.resume_source, self.snapshot_path)
            snapshot_text = job_fit.resume_text(self.snapshot_path)
        except OSError:
            self._cleanup_temp()
            if self.kind is None:
                message = "Cannot snapshot the original resume. Check the DOCX file."
            else:
                message = (
                    f"Cannot create batch {self._source_label()} snapshot. "
                    "Check that the source DOCX is readable."
                )
            raise ValueError(message) from None
        except ValueError:
            self._cleanup_temp()
            if self.kind is None:
                message = (
                    "Source DOCX unavailable or changed. Select and match the resume again before generating."
                )
            else:
                message = (
                    "Source DOCX unavailable or changed. "
                    f"Reselect {self._source_label()} before generating a batch of "
                    f"{self._material_name()}."
                )
            raise ValueError(message) from None
        if snapshot_text != self.resume:
            self._cleanup_temp()
            if self.kind is None:
                message = (
                    "Resume changed. Reselect and match it again before generating."
                )
            else:
                message = (
                    "Source DOCX differs from the template. "
                    f"Reselect {self._source_label()} before generating a batch of "
                    f"{self._material_name()}."
                )
            raise ValueError(message)

        if rules_path is not None:
            self.rules_path = Path(rules_path).expanduser()
        else:
            saved_rules = preferences.get(self._rules_pref_key(), "").strip()
            if saved_rules:
                try:
                    self.rules_path = Path(saved_rules).expanduser()
                except (OSError, RuntimeError, ValueError):
                    self.rules_path = DEFAULT_RULES

        super().__init__(owner)
        self.title(
            f"Batch generation {self._material_name()} · {len(self.records)} jobs"
        )
        self.geometry(
            f"{min(1040, self.winfo_screenwidth() - 80)}x{min(820, self.winfo_screenheight() - 100)}"
        )
        self.transient(owner.winfo_toplevel())
        self.protocol("WM_DELETE_WINDOW", self.close)

        main = ttk.Frame(self, padding=12)
        main.pack(fill="both", expand=True)
        n = len(self.records)
        ttk.Label(
            main,
            text=(
                f"Generate documents · {n} jobs (confirmed descriptions, not yet applied, fixed resume snapshot)"
                if self.kind is None
                else (
                    f"Batch generation {self._material_name()} · Total {n} jobs"
                    f" (confirmed descriptions, not yet applied, "
                    f"{self._source_label()} DOCX snapshot)"
                )
            ),
            wraplength=940,
        ).pack(anchor="w")
        ttk.Label(
            main,
            text=(
                f"Offline until confirmed. Jobs run one at a time. Calls per job: {self.calls} model calls. "
                "Word files export automatically, even if they need review. "
                "Failed exports stay available in Review. Change folders and retry without interrupting the batch. "
                "No automatic retries. Balance or quota errors stop the queue."
                if self.kind is None
                else (
                    f"Offline until confirmed. Jobs run sequentially. Generate "
                    f"{self._material_name()}, per job {self.calls} model calls. "
                    "Word files export automatically, even if they need review. "
                    "Failed exports stay available in Review. Change folders and retry without interrupting the batch. "
                    "No automatic retries. Balance or quota errors stop the queue."
                )
            ),
            wraplength=940,
        ).pack(anchor="w", pady=(2, 4))
        self.source_label = ttk.Label(
            main,
            text="",
            wraplength=940,
        )
        self.source_label.pack(anchor="w", pady=(0, 4))
        self._refresh_source_label()

        retry_failed_row = ttk.Frame(main)
        retry_failed_row.pack(fill="x", pady=(0, 6))
        self.retry_failed_button = ttk.Button(
            retry_failed_row,
            text="Retry failed (0)",
            command=self.retry_failed_jobs,
            state="disabled",
        )
        self.retry_failed_button.pack(side="left")
        self.retry_failed_jobs_button = self.retry_failed_button
        self.retry_failed_hint = ttk.Label(
            retry_failed_row,
            text="When the batch ends, retry only failed jobs after checking the count and cost.",
            wraplength=560,
            foreground="#8a3b12",
        )
        self.retry_failed_hint.pack(side="left", padx=(8, 0), fill="x", expand=True)
        retry_failed_row.bind(
            "<Configure>",
            lambda event: self.retry_failed_hint.configure(
                wraplength=max(180, event.width - 180)
            ),
        )

        rules_top_row = ttk.Frame(main)
        rules_top_row.pack(anchor="w", pady=(0, 4))
        self.edit_rules_button = ttk.Button(
            rules_top_row,
            text="Edit rules",
            command=self.edit_rules,
        )
        self.edit_rules_button.pack(side="left")
        ttk.Label(
            rules_top_row,
            text="This batch only. Source file unchanged.",
        ).pack(side="left", padx=(8, 0))

        model_row = ttk.Frame(main)
        model_row.pack(anchor="w", pady=(0, 4))
        self.model_row = model_row
        ttk.Label(model_row, text="Model").pack(side="left")
        self.model = model if model in MODEL_CHOICES else DEFAULT_MODEL
        self.model_var = tk.StringVar(value=self.model)
        self.model_combo = ttk.Combobox(
            model_row,
            textvariable=self.model_var,
            values=MODEL_CHOICES,
            state="readonly",
            width=12,
        )
        self.model_combo.pack(side="left", padx=(6, 0))
        self.model_combo.bind("<<ComboboxSelected>>", self._on_model_change)
        self.minimize_button = ttk.Button(
            model_row,
            text="Minimize",
            command=lambda: self._root().iconify(),
        )
        self.minimize_button.pack(side="right", padx=(8, 0))

        footer = ttk.Frame(main)
        footer.pack(side="bottom", fill="x", pady=(6, 0))
        bar = ttk.Frame(footer)
        bar.pack(side="bottom", fill="x", pady=(6, 0))
        self.cancel_button = ttk.Button(bar, text="Close", command=self.close)
        self.cancel_button.pack(side="left")
        self.confirm_button = ttk.Button(
            bar,
            text=(
                f"Confirm and start ({n} jobs, {n * self.calls} calls)"
                if self.kind is None
                else (
                    f"Confirm and start {self._material_name()}"
                    f"({n} jobs, {n * self.calls} calls)"
                )
            ),
            command=self.confirm,
        )
        # Keep the primary confirm action packed first on the left so it stays
        # visible on small/DPI-scaled screens when secondary actions clip.
        self.confirm_button.pack(side="left", padx=(6, 0))
        self.open_review_button = ttk.Button(
            bar,
            text="Review selected job",
            command=self.open_review,
            state="disabled",
        )
        self.open_review_button.pack(side="right", padx=(0, 6))
        self.retry_button = ttk.Button(
            bar,
            text="Select unfinished",
            command=self.select_unfinished_jobs,
            state="disabled",
        )
        self.retry_button.pack(side="right", padx=(0, 6))
        self.export_all_button = ttk.Button(
            bar,
            text="Retry export",
            command=self.export_all_unverified,
            state="disabled",
        )
        self.export_all_button.pack(side="right", padx=(0, 6))
        self.stop_button = ttk.Button(
            bar,
            text="Stop after current",
            command=self.stop_after_current,
            state="disabled",
        )
        self.stop_button.pack(side="right", padx=(0, 6))

        output_row = ttk.Frame(footer)
        output_row.pack(fill="x", pady=(4, 0))
        ttk.Label(output_row, text="Output folder").pack(side="left")
        saved_output = preferences.get(OUTPUT_PREF, "").strip()
        self.output_var = tk.StringVar(value=saved_output or str(DEFAULT_OUTPUT_DIR))
        self.output_entry = ttk.Entry(output_row, textvariable=self.output_var)
        self.output_entry.pack(side="left", fill="x", expand=True, padx=(6, 0))
        self.choose_output_button = ttk.Button(
            output_row, text="Choose output folder", command=self.choose_output
        )
        self.choose_output_button.pack(side="left", padx=(6, 0))

        self.warning = ttk.Label(
            footer, text="", wraplength=940, foreground="#8a3b12"
        )
        self.warning.pack(anchor="w", pady=(6, 2))
        self.cost = ttk.Label(footer, text="", wraplength=940)
        self.cost.pack(anchor="w", pady=(0, 2))
        self.status = ttk.Label(
            footer,
            text=(
                f"Nothing sent. Selected {n} jobs. Confirm to go online. "
                "Successful jobs export to Word automatically. If export fails, change folders in Review and retry."
                if self.kind is None
                else (
                    f"Nothing sent. Selected {n} jobs. Confirm to generate "
                    f"{self._material_name()}; Successful jobs export to Word automatically. "
                    "Failed exports remain as drafts. Change folders in Review and retry."
                )
            ),
            wraplength=940,
            foreground="#007666",
        )
        self.status.pack(anchor="w", pady=(0, 2))
        self.success_label = ttk.Label(
            footer,
            text=f"Generated 0 / {n} (separate count)",
            wraplength=940,
        )
        self.success_label.pack(anchor="w", pady=(0, 2))

        tabs = ttk.Notebook(main)
        tabs.pack(fill="both", expand=True, pady=(4, 0))
        self.preview_tabs = tabs

        queue_tab = ttk.Frame(tabs, padding=(0, 4))
        tabs.add(queue_tab, text="Queue and status")
        fields = ("Status", "Job title", "Company", "Review", "Export", "Details")
        self.tree = ttk.Treeview(
            queue_tab, columns=fields, show="headings", selectmode="browse", height=7
        )
        for field, width in zip(fields, (75, 170, 130, 70, 75, 350)):
            self.tree.heading(field, text=field)
            self.tree.column(
                field,
                width=width,
                minwidth=55,
                stretch=field in ("Job title", "Company", "Details"),
            )
        tree_scroll = ttk.Scrollbar(
            queue_tab, orient="vertical", command=self.tree.yview
        )
        self.tree.configure(yscrollcommand=tree_scroll.set)
        tree_scroll.pack(side="right", fill="y")
        self.tree.pack(fill="both", expand=True)
        for jid in self.jids:
            rec = self.records[jid]
            job = rec["job"]
            self.tree.insert(
                "",
                "end",
                iid=jid,
                values=(
                    "Queued",
                    _job_title(job),
                    _job_company(job),
                    "—",
                    "Not exported",
                    "",
                ),
            )
        self.tree.bind("<<TreeviewSelect>>", self._on_tree_select)
        self.tree.bind("<Double-1>", self._on_tree_double_click)

        resume_tab = ttk.Frame(tabs, padding=(0, 4))
        source_tab_text = (
            "Original resume text"
            if self.kind is None
            else f"{self._source_label()} DOCX Text"
        )
        tabs.add(resume_tab, text=source_tab_text)
        source_snapshot_prefix = (
            "Snapshot source: "
            if self.kind is None
            else f"{self._source_label()} Snapshot source: "
        )
        ttk.Label(
            resume_tab,
            text=(
                f"{source_snapshot_prefix}{self.resume_source}"
                " (the source will not be read again)"
            ),
        ).pack(anchor="w")
        self.resume_box = self._text_box(resume_tab, self.resume, height=10)
        self.resume_box.pack(fill="both", expand=True)

        jd_tab = ttk.Frame(tabs, padding=(0, 4))
        tabs.add(jd_tab, text=f"Job descriptions ({n} )")
        ttk.Label(
            jd_tab,
            text="Fixed descriptions for this batch, including titles, companies and sources:",
        ).pack(anchor="w")
        self.jd_box = self._text_box(jd_tab, self._all_jd_preview(), height=10)
        self.jd_box.pack(fill="both", expand=True)

        self.rules_tab = ttk.Frame(tabs, padding=(0, 4))
        tabs.add(self.rules_tab, text="Writing rules")
        ttk.Label(
            self.rules_tab,
            text=(
                "Rules (default prompts/application.md, DOCX / MD / TXT)."
                "Edit rules below for this batch only. The source file will not change. "
                "Rules are validated and saved to a temporary snapshot before confirmation."
                if self.kind is None
                else (
                    "Rules (DOCX / MD / TXT)."
                    "Edit rules below for this batch only. The source file will not change. "
                    "Rules are validated and saved to a temporary snapshot before confirmation."
                )
            ),
            wraplength=940,
        ).pack(anchor="w", pady=(0, 2))
        rules_row = ttk.Frame(self.rules_tab)
        rules_row.pack(fill="x")
        self.rules_var = tk.StringVar(value=str(self.rules_path))
        self.rules_entry = ttk.Entry(
            rules_row, textvariable=self.rules_var, state="readonly"
        )
        self.rules_entry.pack(side="left", fill="x", expand=True)
        self.choose_rules_button = ttk.Button(
            rules_row, text="Change rules", command=self.choose_rules
        )
        self.choose_rules_button.pack(side="left", padx=(6, 0))
        self.restore_rules_button = ttk.Button(
            rules_row, text="Reset to file", command=self.restore_rules
        )
        self.restore_rules_button.pack(side="left", padx=(6, 0))
        self.rules_status = ttk.Label(self.rules_tab, text="", wraplength=940)
        self.rules_status.pack(anchor="w", pady=(2, 1))
        self.rules_box = self._text_box(self.rules_tab, "", height=6)
        self.rules_box.pack(fill="both", expand=True)
        self.rules_box.bind("<<Modified>>", self._on_rules_modified)

        self._load_rules(self.rules_path, initial=True)
        self._update_contact_warning()
        self._update_cost()
        self._set_busy_widgets(False)
        self._refresh_confirm_state()
        self._refresh_export_all_state()
        self._refresh_review_state()
        self._refresh_retry_failed_state()
        self.model_var.trace_add("write", lambda *_: self._on_model_change())

    def _text_box(self, parent, text, height):
        box = ScrolledText(
            parent, height=height, wrap="word", font=("Microsoft YaHei UI", 9)
        )
        box.insert("1.0", text)
        box.configure(state="disabled")
        return box

    def _material_name(self):
        return material_name(self.kind)

    def _source_label(self):
        if self.kind == "resume":
            return "Resume template"
        if self.kind == "cover":
            return "Cover letter template"
        return "Original resume"

    def _rules_pref_key(self):
        return rules_preference(self.kind)

    def _cost_text(self, model, job_count=1):
        return model_cost_text(model, job_count, kind=self.kind, calls=self.calls)

    def _jobs_origin_text(self):
        if self.kind is not None:
            return "Confirmed, unapplied matches. See the descriptions tab for sources."
        return "Confirmed, unapplied resume matches. See the descriptions tab for sources."

    def _refresh_source_label(self):
        label = getattr(self, "source_label", None)
        if label is None:
            return
        try:
            source = (
                "Original resume"
                if self.kind is None
                else self._source_label()
            )
            label.configure(
                text=(
                    f"Source: {source} DOCX {self.resume_source} (fixed snapshot). "
                    f"Writing rules {self.rules_path} (editable for this batch only). "
                    f"Job JD {len(self.records)} ({self._jobs_origin_text()})."
                )
            )
        except tk.TclError:
            pass

    def _all_jd_preview(self):
        parts = []
        for index, jid in enumerate(self.jids, 1):
            rec = self.records[jid]
            job = rec["job"]
            parts.append(
                f"【{index}】{_job_title(job)} · {_job_company(job)}\n"
                f"Source: {_job_source(job)}\n"
                f"{rec['jd_snapshot']}"
            )
        return "\n\n" + ("\n\n" + "-" * 60 + "\n\n").join(parts)

    def _set_rules_box_text(self, text):
        box = getattr(self, "rules_box", None)
        if box is None:
            return
        try:
            box.configure(state="normal")
            box.delete("1.0", "end")
            box.insert("1.0", text)
            box.edit_modified(False)
            locked = (
                self.busy
                or self.started
                or self.closed
                or getattr(self, "_pair_locked", False)
            )
            box.configure(state="disabled" if locked else "normal")
        except tk.TclError:
            pass

    def _read_rules_box(self):
        box = getattr(self, "rules_box", None)
        if box is None:
            return self.rules_text
        try:
            return box.get("1.0", "end-1c")
        except tk.TclError:
            return self.rules_text

    def _validate_rules_text(self, text):
        if not isinstance(text, str) or not text.strip():
            return "Rules cannot be empty."
        if len(text) > resume_draft.MAX_RULES_CHARS:
            return (
                f"Rules exceed the limit ({len(text)}/{resume_draft.MAX_RULES_CHARS} characters)."
            )
        try:
            size = len(text.encode("utf-8"))
        except UnicodeError:
            return "Invalid rules encoding."
        if size > resume_draft.MAX_RULES_BYTES:
            return (
                f"Rules exceed the size limit ({size}/{resume_draft.MAX_RULES_BYTES} bytes)."
            )
        return ""

    def _refresh_rules_controls(self):
        rules_state = (
            "normal"
            if (
                not self.busy
                and not self.started
                and not self.closed
                and not getattr(self, "_pair_locked", False)
            )
            else "disabled"
        )
        for attr in ("choose_rules_button", "edit_rules_button"):
            widget = getattr(self, attr, None)
            if widget is None:
                continue
            try:
                widget.configure(state=rules_state)
            except tk.TclError:
                pass
        restore = getattr(self, "restore_rules_button", None)
        if restore is not None:
            try:
                restore.configure(
                    state="normal"
                    if rules_state == "normal"
                    and bool(getattr(self, "rules_source_text", "").strip())
                    else "disabled"
                )
            except tk.TclError:
                pass
        entry = getattr(self, "rules_entry", None)
        if entry is not None:
            try:
                entry.configure(
                    state="readonly" if rules_state == "normal" else "disabled"
                )
            except tk.TclError:
                pass
        box = getattr(self, "rules_box", None)
        if box is not None:
            try:
                box.configure(state=rules_state)
            except tk.TclError:
                pass

    def _sync_rules_from_box(self):
        text = self._read_rules_box()
        self.rules_text = text
        error = self._validate_rules_text(text)
        self.rules_error = error
        self._update_contact_warning()
        if error:
            message = (
                "Batch rules unavailable: "
                + error
                + " Correct the rules or click Reset to file before confirming."
            )
        else:
            message = (
                f"Batch rules edited ({len(text)} characters). Original file unchanged. "
                "Rules are validated and saved to a temporary snapshot before confirmation."
            )
        try:
            self.rules_status.configure(text=message)
        except (AttributeError, tk.TclError):
            pass
        self._refresh_confirm_state()
        self._refresh_rules_controls()
        return not error

    def _on_rules_modified(self, event=None):
        box = getattr(self, "rules_box", None)
        if box is None:
            return
        try:
            if not bool(box.edit_modified()):
                return
            box.edit_modified(False)
        except tk.TclError:
            return
        if (
            self.busy
            or self.started
            or self.exporting
            or self.closed
            or getattr(self, "_pair_locked", False)
        ):
            return
        self._sync_rules_from_box()

    def edit_rules(self):
        if self.closed or getattr(self, "_pair_locked", False):
            return
        tabs = getattr(self, "preview_tabs", None)
        rules_tab = getattr(self, "rules_tab", None)
        if tabs is not None and rules_tab is not None:
            try:
                tabs.select(rules_tab)
            except tk.TclError:
                pass
        box = getattr(self, "rules_box", None)
        if box is not None and not (self.busy or self.started or self.closed):
            try:
                box.focus_set()
            except tk.TclError:
                pass

    def restore_rules(self):
        if (
            self.busy
            or self.started
            or self.exporting
            or self.closed
            or getattr(self, "_pair_locked", False)
        ):
            return
        text = getattr(self, "rules_source_text", "")
        if not isinstance(text, str) or not text.strip():
            self._set_status(
                "Select a valid rules file before resetting.", True
            )
            self._refresh_rules_controls()
            return
        self._set_rules_box_text(text)
        self.rules_text = text
        self.rules_error = self._validate_rules_text(text)
        self._update_contact_warning()
        if self.rules_error:
            message = "Cannot restore original rules: " + self.rules_error
        else:
            message = (
                f"Original rules restored ({len(text)} characters). Original file unchanged. "
                "A new snapshot will be saved before confirmation."
            )
        try:
            self.rules_status.configure(text=message)
        except (AttributeError, tk.TclError):
            pass
        self._set_status(message)
        self._refresh_confirm_state()
        self._refresh_rules_controls()

    def _load_rules(self, path, initial=False):
        path = Path(path)
        try:
            text = resume_draft._load_rules(path)
            if not isinstance(text, str) or not text.strip():
                raise ValueError("Empty or invalid rules file.")
            invalid = self._validate_rules_text(text)
            if invalid:
                raise ValueError(invalid)
        except Exception as exc:
            message = str(exc) if isinstance(exc, ValueError) else "Cannot read the rules file."
            self.rules_error = message
            self.rules_path = path
            self.rules_text = ""
            self.rules_source_text = ""
            try:
                self.rules_var.set(str(path))
            except (AttributeError, tk.TclError):
                pass
            self._set_rules_box_text("")
            notice = (
                "Rules unavailable: " + message + " Reselect the rules file before sending."
            )
            try:
                self.rules_status.configure(text=notice)
            except (AttributeError, tk.TclError):
                pass
            self._refresh_source_label()
            self._update_contact_warning()
            self._update_cost()
            self._refresh_confirm_state()
            self._refresh_rules_controls()
            return False
        try:
            self.rules_snapshot_path.write_text(text, encoding="utf-8")
        except OSError:
            self.rules_error = "Cannot snapshot the rules."
            self.rules_path = path
            self.rules_text = ""
            self.rules_source_text = ""
            try:
                self.rules_var.set(str(path))
            except (AttributeError, tk.TclError):
                pass
            self._set_rules_box_text("")
            notice = (
                "Cannot snapshot the rules. Reselect the file before sending."
            )
            try:
                self.rules_status.configure(text=notice)
            except (AttributeError, tk.TclError):
                pass
            self._refresh_source_label()
            self._update_contact_warning()
            self._update_cost()
            self._refresh_confirm_state()
            self._refresh_rules_controls()
            return False
        self.rules_path = path
        self.rules_text = text
        self.rules_source_text = text
        self.rules_error = ""
        try:
            self.rules_var.set(str(path))
            self.rules_status.configure(
                text=(
                    f"Original rules loaded and fixed ({len(text)} characters). "
                    "Edit rules for this batch without changing the source file."
                )
            )
        except (AttributeError, tk.TclError):
            pass
        self._set_rules_box_text(text)
        self._refresh_source_label()
        self._update_contact_warning()
        self._update_cost()
        self._refresh_confirm_state()
        self._refresh_rules_controls()
        return True

    def _selected_model(self):
        var = getattr(self, "model_var", None)
        if var is not None:
            try:
                value = var.get()
            except tk.TclError:
                value = ""
            if value in MODEL_CHOICES:
                return value
        return getattr(self, "model", DEFAULT_MODEL)

    def _on_model_change(self, *args):
        self.model = self._selected_model()
        self._update_cost()
        self._update_contact_warning()

    def _update_cost(self):
        label = getattr(self, "cost", None)
        if label is None:
            return
        try:
            label.configure(
                text=self._cost_text(
                    self._selected_model(), len(self.records)
                )
            )
        except tk.TclError:
            pass

    def _update_contact_warning(self):
        label = getattr(self, "warning", None)
        if label is None:
            return
        service = (
            "Codex (ChatGPT allowance)"
            if self._selected_model() == "Codex"
            else "DeepSeek Official API"
        )
        jd_texts = [rec["jd_snapshot"] for rec in self.records.values()]
        hits, text = contact_status(
            self.resume,
            self.rules_text,
            *jd_texts,
            service=service,
        )
        self.contact_hits = hits
        try:
            label.configure(text=text)
        except tk.TclError:
            pass

    def _set_status(self, text, error=False):
        try:
            self.status.configure(
                text=text, foreground="#b00020" if error else "#007666"
            )
        except tk.TclError:
            pass

    def _refresh_confirm_state(self):
        button = getattr(self, "confirm_button", None)
        if button is None:
            return
        try:
            if not button.winfo_exists():
                return
        except tk.TclError:
            return
        valid = bool(self.rules_text.strip()) and not self.rules_error
        ready = (
            valid
            and not self.busy
            and not self.started
            and not self.exporting
            and not self.closed
            and not getattr(self, "_pair_locked", False)
        )
        pair = getattr(self, "pair", None)
        checker = getattr(pair, "confirm_ready", None)
        if ready and callable(checker):
            ready = bool(checker(self))
        try:
            button.configure(state="normal" if ready else "disabled")
        except tk.TclError:
            pass
        updater = getattr(pair, "on_confirm_state_changed", None)
        if callable(updater):
            updater(self)

    def _set_busy_widgets(self, busy):
        locked = bool(getattr(self, "_pair_locked", False))
        state = "disabled" if busy or self.closed or locked else "normal"
        for button in (self.choose_output_button,):
            try:
                button.configure(state=state)
            except tk.TclError:
                pass
        try:
            self.output_entry.configure(state=state)
        except tk.TclError:
            pass
        rules_state = (
            "normal"
            if (
                not busy
                and not self.started
                and not self.closed
                and not locked
            )
            else "disabled"
        )
        self._refresh_rules_controls()
        try:
            self.model_combo.configure(
                state="readonly" if rules_state == "normal" else "disabled"
            )
        except tk.TclError:
            pass
        try:
            self.stop_button.configure(
                state="normal"
                if busy and not self.stop_requested and not self.closed
                else "disabled"
            )
        except tk.TclError:
            pass
        self._refresh_confirm_state()
        self._refresh_export_all_state()
        self._refresh_review_state()
        self._refresh_retry_state()
        self._refresh_retry_failed_state()

    def _refresh_export_all_state(self):
        button = getattr(self, "export_all_button", None)
        if button is None:
            return
        try:
            if not button.winfo_exists():
                return
            ready = (
                bool(self._exportable_records())
                and not self.busy
                and not self.exporting
                and not self.closed
                and not getattr(self, "_pair_locked", False)
            )
            button.configure(state="normal" if ready else "disabled")
        except tk.TclError:
            pass

    def _refresh_review_state(self):
        button = getattr(self, "open_review_button", None)
        if button is None:
            return
        try:
            if not button.winfo_exists():
                return
            selected = self.tree.selection()
            rec = self.records.get(selected[0]) if selected else None
            ready = (
                rec is not None
                and rec.get("draft") is not None
                and not self.busy
                and not self.exporting
                and not self.closed
                and not getattr(self, "_pair_locked", False)
            )
            button.configure(state="normal" if ready else "disabled")
        except tk.TclError:
            pass

    def _on_tree_select(self, *args):
        self._refresh_review_state()

    def _on_tree_double_click(self, event):
        if self.tree.selection():
            self.open_review()

    def _retry_jids(self):
        unfinished = []
        for jid in self.jids:
            rec = self.records.get(jid)
            if rec is None or rec.get("draft") is not None:
                continue
            status = str(rec.get("status") or "")
            if status == "Failed" or status.startswith("Stopped"):
                unfinished.append(jid)
        return unfinished

    def _failed_jids(self):
        failed = []
        for jid in self.jids:
            rec = self.records.get(jid)
            if rec is None or rec.get("draft") is not None:
                continue
            if str(rec.get("status") or "") == "Failed":
                failed.append(jid)
        return failed

    def _current_success_count(self):
        return sum(
            1
            for rec in self.records.values()
            if rec.get("draft") is not None and rec.get("status") != "Failed"
        )

    def _refresh_success_label(self):
        self.success_count = self._current_success_count()
        label = getattr(self, "success_label", None)
        if label is None:
            return
        try:
            label.configure(
                text=f"Generated {self.success_count} / {len(self.records)} (separate count)"
            )
        except tk.TclError:
            pass

    def _refresh_retry_failed_state(self):
        button = getattr(self, "retry_failed_button", None)
        if button is None:
            return
        failed = len(self._failed_jids())
        try:
            if not button.winfo_exists():
                return
            ready = (
                self.started
                and not self.busy
                and not self.exporting
                and not self.closed
                and not getattr(self, "_pair_locked", False)
                and failed > 0
            )
            button.configure(
                text=f"Retry failed ({failed} )",
                state="normal" if ready else "disabled",
            )
        except tk.TclError:
            pass
        hint = getattr(self, "retry_failed_hint", None)
        if hint is None:
            return
        try:
            if failed > 0:
                text = (
                    f"Failed: {failed} jobs. Retry failures only. "
                    f"Estimated {failed * self.calls} model calls. Confirm count and cost first."
                )
            elif self.started:
                text = "No failures to retry. Use Select unfinished for stopped jobs."
            else:
                text = (
                    "After the batch, retry only failed jobs "
                    "(confirm count and cost)."
                )
            hint.configure(text=text)
        except tk.TclError:
            pass

    def _refresh_retry_state(self):
        button = getattr(self, "retry_button", None)
        if button is None:
            return
        try:
            if not button.winfo_exists():
                return
            ready = (
                self.started
                and not self.busy
                and not self.exporting
                and not self.closed
                and not getattr(self, "_pair_locked", False)
                and bool(self._retry_jids())
            )
            button.configure(state="normal" if ready else "disabled")
        except tk.TclError:
            pass

    def select_unfinished_jobs(self):
        if (
            self.closed
            or self.busy
            or self.exporting
            or getattr(self, "_pair_locked", False)
            or not self.started
        ):
            return
        jids = self._retry_jids()
        if not jids:
            self._set_status("No failed or stopped jobs to select.")
            self._refresh_retry_state()
            return
        method = getattr(self.owner, "select_materials_retry", None)
        if not callable(method):
            self._set_status("This window cannot reselect unfinished jobs.", True)
            self._refresh_retry_state()
            return
        try:
            returned = method(list(jids))
        except Exception as exc:
            self._set_status(f"Cannot select unfinished jobs: {exc}", True)
            self._refresh_retry_state()
            return
        if isinstance(returned, (list, tuple, set)):
            visible = list(returned)
        elif isinstance(returned, int):
            visible = list(jids[: max(0, min(returned, len(jids)))])
        else:
            visible = []
        self.retry_visible_jids = list(visible)
        if visible:
            self._set_status(
                f"Selected {len(visible)} visible unfinished jobs in the matching window"
                ". Successful jobs excluded. No automatic closing, retries or charges."
                " For failed exports, change folders in Review and retry before closing."
            )
        else:
            self._set_status(
                "No visible unfinished jobs returned. Selection unchanged"
                ". No automatic closing, retries or charges."
                " For failed exports, change folders in Review and retry before closing."
            )
        self._refresh_retry_state()

    retry_unfinished = select_unfinished_jobs
    select_retry_jobs = select_unfinished_jobs

    def retry_failed_jobs(self):
        if (
            self.closed
            or self.busy
            or self.exporting
            or getattr(self, "_pair_locked", False)
            or not self.started
            or getattr(self, "_retry_confirming", False)
        ):
            return
        pair = getattr(self, "pair", None)
        checker = getattr(pair, "can_start", None)
        if callable(checker):
            allowed = bool(checker(self))
            if not allowed:
                self._set_status(
                    "Wait for paired work or the other document to finish.",
                    True,
                )
                return
        jids = self._failed_jids()
        if not jids:
            self._set_status("No failed jobs to retry.")
            self._refresh_retry_failed_state()
            return
        stale_error = self._validate_live_jobs(jids, retry=True)
        if stale_error:
            self._set_status(stale_error, True)
            self._refresh_retry_failed_state()
            return
        model = getattr(self, "model", None)
        if model not in MODEL_CHOICES:
            model = self._selected_model()
        key = ""
        if model != "Codex":
            try:
                key = self.page.model_key()
            except Exception:
                key = ""
            if not isinstance(key, str):
                key = ""
            key = key.strip()
            if not key:
                self._set_status(
                    "Enter a key under Models & location and retry.", True
                )
                self._refresh_retry_failed_state()
                return
        out_text = self.output_var.get().strip()
        if not out_text:
            self._set_status("Choose an output folder.", True)
            self._refresh_retry_failed_state()
            return
        try:
            output_dir = Path(out_text).expanduser()
            if output_dir.exists() and not output_dir.is_dir():
                self._set_status("Output path is not a folder. Choose another.", True)
                self._refresh_retry_failed_state()
                return
        except (OSError, RuntimeError, ValueError):
            self._set_status("Invalid output folder. Choose another.", True)
            self._refresh_retry_failed_state()
            return
        count = len(jids)
        self._retry_confirming = True
        try:
            button = getattr(self, "retry_failed_button", None)
            if button is not None:
                try:
                    button.configure(state="disabled")
                except tk.TclError:
                    pass
            confirmed = messagebox.askyesno(
                "Retry failed jobs",
                (
                    f"Retry only {count} failed jobs. Successful, stopped and exported jobs stay unchanged.\n"
                    f"Original model: {model}, batch rules and "
                    f"{self._source_label()} DOCX snapshot. "
                    f"Estimated {count * self.calls} model calls. Charges may apply.\n"
                    f"{self._cost_text(model, count)}\n"
                    "No automatic retries or duplicate requests. Retry these "
                    f"{count} failed jobs?"
                ),
                parent=self,
            )
        finally:
            self._retry_confirming = False
        if not confirmed:
            self._refresh_retry_failed_state()
            return
        if self.closed or self.busy or self.exporting:
            self._refresh_retry_failed_state()
            return
        failed_set = set(self._failed_jids())
        jids = [jid for jid in jids if jid in failed_set]
        if not jids:
            self._set_status("Job status changed. No failures left to retry.")
            self._refresh_retry_failed_state()
            return
        stale_error = self._validate_live_jobs(jids, retry=True)
        if stale_error:
            self._set_status(stale_error, True)
            self._refresh_retry_failed_state()
            return
        try:
            preferences.set_value(OUTPUT_PREF, str(output_dir))
        except Exception:
            pass
        self.output_dir = output_dir
        self.model = model
        self._reset_poll_warnings()
        self.stop_requested = False
        self.fatal_stop = False
        self.fatal_message = ""
        self.last_error = ""
        self.retry_mode = True
        self._active_jids = list(jids)
        for jid in jids:
            rec = self.records.get(jid)
            if rec is None:
                continue
            rec["status"] = "Queued"
            rec["error"] = ""
            rec["export_error"] = ""
            rec["export_path"] = None
            self._update_row(jid)
        self.busy = True
        self._set_busy_widgets(True)
        self._refresh_confirm_state()
        self._set_status(
            f"Retrying only {len(jids)} failed jobs"
            f" (same model, rules and {self._source_label()} snapshot. "
            f"per job {self.calls} model calls. Automatic export on success. No retries). Do not resubmit…"
        )
        self._start_worker(model, key, list(jids))
        self.after(80, self._poll)

    retry_failed = retry_failed_jobs
    retry_failed_materials = retry_failed_jobs

    def _validate_live_jobs(self, jids=None, retry=False):
        page = self.page
        db = getattr(page, "db", None)
        detail_fn = getattr(db, "detail", None)
        if not callable(detail_fn):
            if retry:
                return "Cannot recheck the library. Retry later."
            return "Cannot verify jobs. Close and select again."
        targets = self.jids if jids is None else list(jids)

        def blocked(send_message, retry_message):
            return retry_message if retry else send_message

        for jid in targets:
            rec = self.records.get(jid)
            if rec is None:
                return blocked(
                    "Queue incomplete. Close and select again.",
                    "Queue incomplete. Reopen before retrying.",
                )
            snapshot = rec["job"]
            title = _job_title(snapshot)
            try:
                current = detail_fn(jid)
            except KeyError:
                return blocked(
                    f"Job {title} no longer exists. Sending blocked. "
                    "Close and select again.",
                    f"Job {title} no longer exists. Retry blocked. "
                    "Close and reopen.",
                )
            except Exception as exc:
                reason = str(exc) or type(exc).__name__
                return blocked(
                    f"Cannot recheck job {title}: {reason}.Sending blocked. "
                    "Close and select again.",
                    f"Cannot recheck job {title}: {reason}.Retry blocked. "
                    "Try again later.",
                )
            if not isinstance(current, dict):
                return blocked(
                    f"Job {title} has invalid data. Close and select again.",
                    f"Job {title} has invalid data. Try again later.",
                )
            current_jid = current.get("job_id")
            if (
                current_jid not in (None, "")
                and str(current_jid) != str(jid)
            ):
                return blocked(
                    f"Job {title} ID mismatch. Sending blocked. "
                    "Close and select again.",
                    f"Job {title} ID mismatch. Retry blocked. "
                    "Close and reopen.",
                )
            if current.get("deleted"):
                return blocked(
                    f"Job {title} was deleted. Close and select again.",
                    f"Job {title} was deleted. Close and reopen.",
                )
            if current.get("stage") != "Not applied":
                return blocked(
                    f"Job {title} is no longer at the Not applied stage. Sending blocked. "
                    "Close and select again.",
                    f"Job {title} is no longer at the Not applied stage. Retry blocked. "
                    "Close and reopen.",
                )
            changed = any(
                str(snapshot.get(field) or "") != str(current.get(field) or "")
                for field in ("title", "company", "jd")
            )
            if changed:
                return blocked(
                    f"Job {title} title, company or description changed. Sending blocked. "
                    "Close and select again.",
                    f"Job {title} title, company or description changed. Retry blocked. "
                    "Close and reopen.",
                )
            current_label = current.get("jd_label")
            if current_label not in (None, "") and current_label != "Confirmed":
                return blocked(
                    f"Job {title} description confirmation changed. Sending blocked. "
                    "Close and select again.",
                    f"Job {title} confirmation status changed. Retry blocked. "
                    "Close and reopen.",
                )
        return ""

    def choose_rules(self):
        if (
            self.busy
            or self.started
            or self.exporting
            or self.closed
            or getattr(self, "_pair_locked", False)
        ):
            return
        pref = self._rules_pref_key()
        options = dict(
            parent=self,
            title="Choose rules",
            filetypes=[("Rules files", "*.docx *.md *.txt"), ("All files", "*.*")],
        )
        saved = preferences.get(pref, "").strip()
        if saved:
            try:
                saved_path = Path(saved).expanduser()
            except (OSError, RuntimeError, ValueError):
                saved_path = None
            if saved_path is not None:
                options["initialfile"] = saved_path.name
                initial = preferences.initial_dir(pref)
                if not initial:
                    try:
                        if saved_path.parent.is_dir():
                            initial = str(saved_path.parent)
                    except (OSError, RuntimeError, ValueError):
                        initial = ""
                if initial:
                    options["initialdir"] = initial
        path = filedialog.askopenfilename(**options)
        if not path:
            return
        try:
            remembered = str(Path(path).expanduser())
        except (OSError, RuntimeError, ValueError):
            remembered = str(path)
        preferences.set_value(pref, remembered)
        self._load_rules(path)

    def choose_output(self):
        if (
            self.busy
            or self.exporting
            or self.closed
            or getattr(self, "_pair_locked", False)
        ):
            return
        current = self.output_var.get().strip()
        initial = ""
        if current:
            try:
                if Path(current).expanduser().is_dir():
                    initial = current
            except (OSError, RuntimeError, ValueError):
                initial = ""
        if not initial:
            initial = preferences.initial_dir(OUTPUT_PREF)
        if not initial:
            try:
                initial = str(Path.home())
            except Exception:
                initial = ""
        path = filedialog.askdirectory(
            **dict(
                parent=self,
                title="Choose output folder",
                **({"initialdir": initial} if initial else {}),
            )
        )
        if path:
            self.output_var.set(path)
            preferences.set_value(OUTPUT_PREF, str(Path(path).expanduser()))

    def _update_row(self, jid):
        rec = self.records.get(jid)
        if rec is None:
            return
        try:
            if not self.tree.winfo_exists():
                return
            if rec.get("draft") is None:
                verify_text = "—"
            else:
                verify_text = "Verify" if rec.get("needs_verification") else "No flags"
            if rec.get("export_path") is not None:
                export_text = "Exported"
            elif rec.get("export_error"):
                export_text = "Export failed"
            else:
                export_text = "Not exported"
            status_text = str(rec.get("status", "Queued"))
            note_text = ""
            if rec.get("draft") is None:
                if status_text == "Failed":
                    note_text = str(rec.get("error") or "Generation failed")
            else:
                skipped_edits = rec.get("skipped_edit_count", 0)
                if (
                    not isinstance(skipped_edits, int)
                    or isinstance(skipped_edits, bool)
                    or skipped_edits < 0
                ):
                    skipped_edits = 0
                if skipped_edits > 0:
                    note_text = f"Skip {skipped_edits} invalid edits. Original text kept"
                    reasons = str(rec.get("skipped_edit_reasons") or "").strip()
                    if reasons:
                        note_text += f": {reasons}"
                elif rec.get("export_error"):
                    note_text = str(rec.get("export_error"))
            job = rec["job"]
            self.tree.item(
                jid,
                values=(
                    status_text,
                    _job_title(job),
                    _job_company(job),
                    verify_text,
                    export_text,
                    note_text,
                ),
            )
        except tk.TclError:
            pass

    def _mark_remaining_stopped(self, label):
        for jid in self.jids:
            rec = self.records[jid]
            if rec.get("status") == "Queued":
                rec["status"] = label
                self._update_row(jid)

    def confirm(self):
        if self.busy or self.started or self.exporting or self.closed:
            return
        pair = getattr(self, "pair", None)
        checker = getattr(pair, "can_start", None)
        if callable(checker):
            allowed = bool(checker(self))
            if not allowed:
                self._set_status(
                    "Wait for paired work or the other document to finish.",
                    True,
                )
                return
        elif getattr(self, "_pair_locked", False):
            return
        stale_error = self._validate_live_jobs()
        if stale_error:
            self._set_status(stale_error, True)
            self._refresh_confirm_state()
            return
        if not self.resume.strip():
            self._set_status(
                f"{self._source_label()} Cannot generate from empty text.", True
            )
            return
        rules_text = self._read_rules_box()
        self.rules_text = rules_text
        self.rules_error = self._validate_rules_text(rules_text)
        self._update_contact_warning()
        if self.rules_error or not self.rules_text.strip():
            message = self.rules_error or "Rules cannot be empty."
            try:
                self.rules_status.configure(text="Batch rules unavailable: " + message)
            except (AttributeError, tk.TclError):
                pass
            self._set_status(
                "Rules unavailable: "
                + message
                + " Correct or reselect the rules before sending.",
                True,
            )
            self._refresh_confirm_state()
            self._refresh_rules_controls()
            return
        model = self._selected_model()
        key = ""
        if model != "Codex":
            try:
                key = self.page.model_key()
            except Exception:
                key = ""
            if not isinstance(key, str):
                key = ""
            key = key.strip()
            if not key:
                self._set_status(
                    "Enter a key under Models & location and retry.", True
                )
                return
        out_text = self.output_var.get().strip()
        if not out_text:
            self._set_status("Choose an output folder.", True)
            return
        try:
            output_dir = Path(out_text).expanduser()
            if output_dir.exists() and not output_dir.is_dir():
                self._set_status("Output path is not a folder. Choose another.", True)
                return
        except (OSError, RuntimeError, ValueError):
            self._set_status("Invalid output folder. Choose another.", True)
            return
        try:
            self.rules_snapshot_path.write_text(self.rules_text, encoding="utf-8")
        except OSError:
            self._set_status("Cannot create preview. Close and retry.", True)
            return
        try:
            preferences.set_value(OUTPUT_PREF, str(output_dir))
        except Exception:
            pass
        self.output_dir = output_dir
        self.model = model
        self._active_jids = list(self.jids)
        self.retry_mode = False
        self.busy = True
        self.started = True
        self.stop_requested = False
        self.fatal_stop = False
        self.fatal_message = ""
        self.last_error = ""
        self._set_busy_widgets(True)
        self._refresh_confirm_state()
        if self.kind is None and model == "Codex":
            self._set_status(
                f"Generating sequentially ({len(self.records)} jobs using your ChatGPT allowance, "
                f"no DeepSeek key or balance check. Calls per job: {self.calls} ). Do not resubmit…"
            )
        elif self.kind is None:
            self._set_status(
                f"Generating sequentially ({len(self.records)} jobs. DeepSeek will check the balance. "
                f"Per job: {self.calls} calls. No retries). Do not resubmit…"
            )
        elif model == "Codex":
            self._set_status(
                f"Generating sequentially {self._material_name()}"
                f" (total: {len(self.records)} jobs using your ChatGPT allowance, "
                f"no DeepSeek key or balance check. Calls per job: {self.calls} ). Do not resubmit…"
            )
        else:
            self._set_status(
                f"Generating sequentially {self._material_name()}"
                f" (total: {len(self.records)} jobs. DeepSeek will check the balance. "
                f"Per job: {self.calls} calls. No retries). Do not resubmit…"
            )
        self._start_worker(model, key)
        self.after(80, self._poll)

    def _generate_one(self, model, key, jd, resume, rules_path, kind=None):
        effective_kind = normalize_kind(
            kind if kind is not None else getattr(self, "kind", None)
        )
        return generate_with_model(
            model, key, jd, resume, rules_path, kind=effective_kind,
            calls=getattr(self, "calls", 1),
        )

    def _set_page_batch_active(self, active):
        page = getattr(self, "page", None)
        if page is None:
            return True
        failed = False
        if active:
            if getattr(self, "_page_batch_started", False):
                return True
            begin = getattr(page, "begin_material_batch", None)
            if callable(begin):
                try:
                    begin()
                except Exception:
                    failed = True
                    logger.warning(_WARN_PAGE_BATCH)
                else:
                    self._page_batch_started = True
                    return True
            setter = getattr(page, "set_material_batch_active", None)
            if callable(setter):
                try:
                    setter(True)
                except Exception:
                    logger.warning(_WARN_PAGE_BATCH)
                    return False
                self._page_batch_started = True
                return not failed
            return not failed
        if not getattr(self, "_page_batch_started", False):
            return True
        self._page_batch_started = False
        end = getattr(page, "end_material_batch", None)
        if callable(end):
            try:
                end()
            except Exception:
                failed = True
                logger.warning(_WARN_PAGE_BATCH)
            else:
                return True
        setter = getattr(page, "set_material_batch_active", None)
        if callable(setter):
            try:
                setter(False)
            except Exception:
                logger.warning(_WARN_PAGE_BATCH)
                return False
            return not failed
        return not failed

    def _start_worker(self, model, key, jids=None):
        output_dir = self.output_dir
        snapshot_path = self.snapshot_path
        rules_path = self.rules_snapshot_path
        targets = list(self.jids) if jids is None else list(jids)
        tasks = self._snapshot_worker_tasks(
            targets, output_dir, snapshot_path, rules_path, self.resume
        )
        context = {
            "tasks": tasks,
            "output_dir": output_dir,
            "snapshot_path": snapshot_path,
            "rules_snapshot_path": rules_path,
            "resume": self.resume,
        }
        with self._temp_lock:
            self._worker_alive = True
            self._cleanup_pending = False
        self._set_page_batch_active(True)
        try:
            thread = threading.Thread(
                target=self._work, args=(model, key, jids, context), daemon=True
            )
            self._worker_thread = thread
            thread.start()
        except Exception:
            with self._temp_lock:
                self._worker_alive = False
            self._set_page_batch_active(False)
            raise

    def _snapshot_worker_tasks(self, targets, output_dir, snapshot_path, rules_path, resume):
        tasks = []
        for jid in targets:
            rec = self.records.get(jid)
            if rec is None:
                continue
            job_snapshot = copy.deepcopy(rec.get("job") or {})
            sources = job_snapshot.get("sources")
            job_snapshot["sources"] = (
                copy.deepcopy(sources) if isinstance(sources, list) else []
            )
            tasks.append(
                {
                    "jid": jid,
                    "job": job_snapshot,
                    "jd_snapshot": rec.get("jd_snapshot") or "",
                    "resume": resume,
                    "rules_path": Path(rules_path),
                    "snapshot_path": Path(snapshot_path),
                    "output_dir": Path(output_dir) if output_dir is not None else None,
                }
            )
        return tasks

    def _export_snapshot(self, draft, job_snapshot, output_dir, snapshot_path):
        if output_dir is None:
            raise ValueError("Choose an output folder.")
        module = application_export
        if module is None:
            module = importlib.import_module("application_export")
        result = self._call_export(
            module,
            Path(snapshot_path),
            job_snapshot,
            draft,
            Path(output_dir),
        )
        return result if isinstance(result, Path) else Path(result)

    def _call_export(self, module, *args):
        lock = getattr(self, "_pair_export_lock", None)
        if lock is None:
            return module.export_application(*args)
        with lock:
            return module.export_application(*args)

    def _finalize_generated_draft(self, task, value):
        skipped_edits, skipped_reasons = _skipped_edit_info(value)
        items = _verification_items(value, task["resume"])
        export_path = None
        export_error = ""
        try:
            export_path = self._export_snapshot(
                value,
                task["job"],
                task["output_dir"],
                task["snapshot_path"],
            )
        except Exception as exc:
            export_error = str(exc) or type(exc).__name__
        return {
            "verification_items": items,
            "needs_verification": bool(items),
            "skipped_edit_count": skipped_edits,
            "skipped_edit_reasons": skipped_reasons,
            "export_path": export_path,
            "export_error": export_error,
        }

    def _finish_worker(self):
        with self._temp_lock:
            self._worker_alive = False
            cleanup = bool(self._cleanup_pending or self.closed)
            if cleanup:
                self._cleanup_pending = False
        if cleanup:
            self._cleanup_temp()

    def _work(self, model, key, jids=None, context=None):
        ctx = context if isinstance(context, dict) else {}
        tasks = ctx.get("tasks")
        if not isinstance(tasks, list):
            targets = list(self.jids) if jids is None else list(jids)
            output_dir = ctx.get("output_dir", self.output_dir)
            snapshot_path = ctx.get("snapshot_path", self.snapshot_path)
            rules_path = ctx.get("rules_snapshot_path", self.rules_snapshot_path)
            resume = ctx.get("resume", self.resume)
            tasks = self._snapshot_worker_tasks(
                targets, output_dir, snapshot_path, rules_path, resume
            )
        try:
            for index, task in enumerate(tasks):
                if self.stop_requested or self.closed:
                    break
                jid = task["jid"]
                self.events.put(("started", jid, index))
                try:
                    value = self._generate_one(
                        model,
                        key,
                        task["jd_snapshot"],
                        task["resume"],
                        task["rules_path"],
                    )
                except core.ApiError as exc:
                    message = str(exc) or "Model call failed."
                    fatal = _is_quota_error(message)
                    self.events.put(("error", jid, message, fatal))
                    if fatal:
                        break
                except Exception:
                    if model == "Codex":
                        message = "Codex Generation interrupted. Check ChatGPT sign-in or model settings."
                    else:
                        message = "Generation interrupted. Check model settings."
                    self.events.put(("error", jid, message, False))
                else:
                    payload = self._finalize_generated_draft(task, value)
                    self.events.put(("success", jid, value, payload))
                if self.stop_requested or self.closed:
                    break
        finally:
            self._finish_worker()
            self.events.put(("done",))

    _POLL_INTERVAL_MS = 80
    _POLL_MAX_EVENTS = 24
    _POLL_BUDGET_SECONDS = 0.025

    def _poll(self):
        if self.closed:
            return
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return
        except Exception:
            logger.warning(_WARN_POLL_EVENT)
            return
        processed = 0
        deadline = time.monotonic() + self._POLL_BUDGET_SECONDS
        try:
            while processed < self._POLL_MAX_EVENTS:
                if processed and time.monotonic() >= deadline:
                    break
                try:
                    event = self.events.get_nowait()
                except queue.Empty:
                    break
                except Exception:
                    self._record_poll_failure(
                        safe_text=_POLL_EVENT_ERROR_TEXT,
                        log_warning=True,
                        warning=_WARN_POLL_EVENT,
                    )
                    self._set_status_safely(_POLL_EVENT_ERROR_TEXT, True)
                    break
                processed += 1
                kind = event[0] if isinstance(event, tuple) and event else None
                try:
                    self._handle_event(event)
                except Exception:
                    jid = None
                    if (
                        kind in ("started", "success", "error")
                        and isinstance(event, tuple)
                        and len(event) >= 2
                    ):
                        jid = event[1]
                    if kind == "success" and isinstance(event, tuple):
                        self._salvage_poll_success_event(event)
                    self._record_poll_failure(
                        jid=jid,
                        safe_text=_POLL_EVENT_ERROR_TEXT,
                        log_warning=True,
                        warning=_WARN_POLL_DONE if kind == "done" else _WARN_POLL_EVENT,
                    )
                    if kind == "done":
                        try:
                            self._force_finish_done()
                        except Exception:
                            logger.warning(_WARN_FORCE_FINISH)
                            self._recover_done_failure()
                        self._set_status_safely(_POLL_DONE_ERROR_TEXT, True)
                    else:
                        self._set_status_safely(_POLL_EVENT_ERROR_TEXT, True)
                if kind == "done":
                    break
        finally:
            try:
                if not self.closed and self.winfo_exists():
                    if self.busy or not self.events.empty():
                        self.after(self._POLL_INTERVAL_MS, self._poll)
            except tk.TclError:
                pass
            except Exception:
                logger.warning(_WARN_POLL_SCHEDULE)

    def _force_finish_done(self):
        self._apply_done_cleanup()

    def _recover_done_failure(self):
        try:
            self._apply_done_cleanup()
        except Exception:
            logger.warning(_WARN_FORCE_FINISH)

    def _apply_done_cleanup(self):
        self.busy = False
        try:
            self.retry_mode = False
        except Exception:
            logger.warning(_WARN_FORCE_FINISH)
        try:
            self._active_jids = list(getattr(self, "jids", None) or [])
        except Exception:
            logger.warning(_WARN_FORCE_FINISH)
        try:
            page_ok = self._set_page_batch_active(False)
        except Exception:
            logger.warning(_WARN_FORCE_FINISH)
        else:
            if page_ok is False:
                logger.warning(_WARN_FORCE_FINISH)
        try:
            self._refresh_success_label()
        except Exception:
            logger.warning(_WARN_FORCE_FINISH)
        busy_ok = False
        try:
            self._set_busy_widgets(False)
            busy_ok = True
        except Exception:
            logger.warning(_WARN_FORCE_FINISH)
        if not busy_ok:
            for name in (
                "_refresh_confirm_state",
                "_refresh_export_all_state",
                "_refresh_review_state",
                "_refresh_retry_state",
                "_refresh_retry_failed_state",
            ):
                refresh = getattr(self, name, None)
                if not callable(refresh):
                    continue
                try:
                    refresh()
                except Exception:
                    logger.warning(_WARN_FORCE_FINISH)
        pair = getattr(self, "pair", None)
        recovered_hook = getattr(pair, "on_batch_recovered", None)
        if callable(recovered_hook):
            try:
                recovered_hook(self)
            except Exception:
                logger.warning(_WARN_PAIR_DONE)

    def _poll_failure_count(self):
        count = getattr(self, "_poll_event_failures", 0)
        if not isinstance(count, int) or isinstance(count, bool) or count < 0:
            return 0
        return count

    def _notify_warning_count(self):
        count = getattr(self, "_notify_failures", 0)
        if not isinstance(count, int) or isinstance(count, bool) or count < 0:
            return 0
        return count

    def _record_notify_warning(self):
        self._notify_failures = self._notify_warning_count() + 1
        self._notify_error_text = _NOTIFY_ERROR_TEXT

    def _reset_poll_warnings(self):
        self._poll_event_failures = 0
        self._poll_error_text = ""
        self._notify_failures = 0
        self._notify_error_text = ""

    def _record_poll_failure(
        self,
        jid=None,
        safe_text=None,
        log_warning=True,
        warning=_WARN_POLL_EVENT,
    ):
        if log_warning:
            logger.warning(warning)
        self._poll_event_failures = self._poll_failure_count() + 1
        text = (
            safe_text
            if isinstance(safe_text, str) and safe_text
            else _POLL_EVENT_ERROR_TEXT
        )
        self._poll_error_text = text
        self.last_error = text
        if jid is not None:
            self._mark_poll_failed_record(jid, text)

    def _salvage_poll_success_event(self, event):
        try:
            if len(event) < 3:
                return
            jid = event[1]
            records = getattr(self, "records", None)
            if not isinstance(records, dict):
                return
            rec = records.get(jid)
            if not isinstance(rec, dict):
                return
            if rec.get("draft") is None:
                rec["draft"] = event[2]
            if len(event) >= 4 and isinstance(event[3], dict):
                payload = event[3]
                export_path = payload.get("export_path")
                if rec.get("export_path") is None and export_path is not None:
                    try:
                        rec["export_path"] = (
                            export_path
                            if isinstance(export_path, Path)
                            else Path(export_path)
                        )
                    except (OSError, RuntimeError, TypeError, ValueError):
                        logger.warning(_WARN_SALVAGE_PATH)
                export_error = payload.get("export_error")
                if not rec.get("export_error") and isinstance(export_error, str):
                    rec["export_error"] = export_error
        except Exception:
            logger.warning(_WARN_POLL_EVENT)

    def _mark_poll_failed_record(self, jid, safe_text):
        records = getattr(self, "records", None)
        if not isinstance(records, dict):
            return
        rec = records.get(jid)
        if not isinstance(rec, dict):
            return
        rec["status"] = "Failed"
        if not rec.get("error"):
            rec["error"] = safe_text
        try:
            self._update_row(jid)
        except Exception:
            logger.warning(_WARN_POLL_EVENT)
        try:
            self._refresh_success_label()
        except Exception:
            logger.warning(_WARN_POLL_EVENT)

    def _set_status_safely(self, text, error=False):
        try:
            self._set_status(text, error)
        except Exception:
            logger.warning(_WARN_POLL_EVENT)

    def _handle_event(self, event):
        kind = event[0]
        if kind == "started":
            _, jid, index = event
            rec = self.records.get(jid)
            if rec is None:
                return
            rec["status"] = "Generating"
            self._update_row(jid)
            if getattr(self, "retry_mode", False):
                total = len(getattr(self, "_active_jids", None) or self.jids)
                self._set_status(
                    f"Retrying failed job {index + 1} / {total} : "
                    f"{_job_title(rec['job'])}"
                    f" (original model and rules/{self._source_label()} snapshot. No automatic retries)"
                )
            else:
                if self.kind is None:
                    self._set_status(
                        f"Generating job {index + 1} / {len(self.records)} : "
                        f"{_job_title(rec['job'])} (automatic export on success, no retries)"
                    )
                else:
                    self._set_status(
                        f"Generating job {index + 1} / {len(self.records)} jobs · "
                        f"{self._material_name()}: {_job_title(rec['job'])}"
                        " (automatic export on success, no retries)"
                    )
        elif kind == "success":
            _, jid, value, *rest = event
            rec = self.records.get(jid)
            if rec is None:
                return
            rec["status"] = "Succeeded"
            rec["draft"] = value
            rec["error"] = ""
            payload = rest[0] if rest and isinstance(rest[0], dict) else None
            if payload is None:
                skipped_edits, skipped_reasons = _skipped_edit_info(value)
                items = _verification_items(value, self.resume)
            else:
                skipped_edits = payload.get("skipped_edit_count", 0)
                if (
                    not isinstance(skipped_edits, int)
                    or isinstance(skipped_edits, bool)
                    or skipped_edits < 0
                ):
                    skipped_edits = 0
                skipped_reasons = payload.get("skipped_edit_reasons", "")
                if not isinstance(skipped_reasons, str):
                    skipped_reasons = ""
                items = payload.get("verification_items", [])
                if not isinstance(items, list):
                    items = list(items) if isinstance(items, (list, tuple)) else []
            rec["skipped_edit_count"] = skipped_edits
            rec["skipped_edit_reasons"] = skipped_reasons
            rec["verification_items"] = items
            rec["needs_verification"] = bool(items)
            rec["export_path"] = None
            rec["export_error"] = ""
            self._refresh_success_label()
            self._update_row(jid)
            skip_note = (
                f"; Skip {skipped_edits} invalid edits. Original text retained"
                if skipped_edits > 0
                else ""
            )
            verify_note = (
                "Verify new claims in Review" if items else "No flags"
            )
            if payload is None:
                try:
                    path = self._auto_export_record(rec)
                except Exception as exc:
                    export_path = None
                    export_error = str(exc) or type(exc).__name__
                else:
                    export_path = path
                    export_error = ""
            else:
                export_path = payload.get("export_path")
                export_error = str(payload.get("export_error") or "")
                if export_path is not None:
                    try:
                        export_path = (
                            export_path
                            if isinstance(export_path, Path)
                            else Path(export_path)
                        )
                    except (OSError, RuntimeError, TypeError, ValueError):
                        export_path = None
                        if not export_error:
                            export_error = "Invalid export path."
            if export_path is None and not export_error:
                export_error = "Automatic export produced no file."
            if export_error:
                rec["export_path"] = None
                rec["export_error"] = export_error
                self._update_row(jid)
                self._set_status(
                    f"Generated but automatic export failed: {_job_title(rec['job'])}"
                    f"({verify_note}{skip_note}): {export_error}; "
                    "Draft saved. Change the output folder in Review and retry export "
                    "(no generation or model call).",
                    True,
                )
            else:
                rec["export_path"] = export_path
                rec["export_error"] = ""
                self._update_row(jid)
                notified = self._notify_materials_refreshed(jid, export_path)
                if notified:
                    self._set_status(
                        f"Generated and exported: {_job_title(rec['job'])}"
                        f"({verify_note}{skip_note})→ {export_path}"
                    )
                else:
                    self._record_notify_warning()
                    self._set_status(
                        f"Generated and exported: {_job_title(rec['job'])}"
                        f"({verify_note}{skip_note})→ {export_path}; "
                        f"{_NOTIFY_ERROR_TEXT}",
                        True,
                    )
            self._refresh_export_all_state()
            self._refresh_review_state()
            self._refresh_retry_failed_state()
        elif kind == "error":
            _, jid, message, fatal = event
            rec = self.records.get(jid)
            if rec is None:
                return
            rec["status"] = "Failed"
            rec["error"] = message
            self.last_error = message
            self._update_row(jid)
            self._set_status(
                f"Generation failed: {_job_title(rec['job'])}: {message} (no automatic retries)", True
            )
            if fatal:
                self.fatal_stop = True
                self.fatal_message = message
                fatal_label = _fatal_error_label(message)
                self._mark_remaining_stopped(f"Stopped ({fatal_label})")
                self._set_status(
                    f"{fatal_label}, Stopped remaining jobs: {message}"
                    f" (total: {len(self.records)} jobs. No automatic retries. "
                    f"Succeeded {self.success_count}/{len(self.records)})",
                    True,
                )
            self._refresh_retry_failed_state()
        elif kind == "done":
            if self.stop_requested:
                self._mark_remaining_stopped("Stopped after current job")
            elif self.fatal_stop:
                self._mark_remaining_stopped(
                    f"Stopped ({_fatal_error_label(self.fatal_message)})"
                )
            self.busy = False
            try:
                page_batch_ok = self._set_page_batch_active(False)
            except Exception:
                logger.warning(_WARN_PAGE_BATCH)
                page_batch_ok = False
            if page_batch_ok is False:
                self._record_poll_failure(
                    safe_text=_POLL_EVENT_ERROR_TEXT,
                    log_warning=False,
                )
            was_retry = bool(getattr(self, "retry_mode", False))
            self.retry_mode = False
            self._active_jids = list(self.jids)
            self._set_busy_widgets(False)
            self._refresh_success_label()
            self._refresh_confirm_state()
            self._refresh_export_all_state()
            self._refresh_review_state()
            self._refresh_retry_state()
            self._refresh_retry_failed_state()
            failed = sum(
                1 for rec in self.records.values() if rec.get("status") == "Failed"
            )
            stopped = sum(
                1
                for rec in self.records.values()
                if str(rec.get("status", "")).startswith("Stopped")
            )
            exported = sum(
                1
                for rec in self.records.values()
                if rec.get("draft") is not None
                and rec.get("export_path") is not None
            )
            export_failed = sum(
                1
                for rec in self.records.values()
                if rec.get("draft") is not None
                and rec.get("export_path") is None
            )
            poll_errors = self._poll_failure_count()
            prefix = ""
            if self.fatal_stop:
                prefix = (
                    f"Due to {_fatal_error_label(self.fatal_message)} Stop"
                    f"({self.fatal_message}); "
                )
            elif self.stop_requested:
                prefix = "Stopped after the current job as requested. "
            suffix = (
                f" Latest error: {self.last_error}"
                if failed and self.last_error and not self.fatal_stop
                else ""
            )
            retry_note_parts = []
            failed_jids = self._failed_jids()
            if failed_jids:
                retry_note_parts.append(
                    f"Click Retry failed jobs to retry only "
                    f"{len(failed_jids)} failed jobs (cost confirmation required)"
                )
            if export_failed:
                retry_note_parts.append(
                    f"Export failed {export_failed} drafts. Change output folder and click Retry export "
                    "(unsaved drafts only, no model calls)"
                )
            unfinished = self._retry_jids()
            if unfinished:
                retry_note_parts.append(
                    f"Click Select unfinished to reselect "
                    f"{len(unfinished)} unfinished jobs"
                )
            retry_note = ""
            if retry_note_parts:
                retry_note = (
                    " " + "; ".join(retry_note_parts)
                    + ". No automatic closing, retries or charges."
                )
            poll_note = ""
            if poll_errors:
                poll_note = (
                    f" Status update errors {poll_errors} times (excluded from successes, see diagnostics): "
                    f"{_POLL_EVENT_ERROR_TEXT}"
                )
            notify_warnings = self._notify_warning_count()
            notify_note = ""
            if notify_warnings:
                notify_note = (
                    f" Document list refresh errors {notify_warnings} times"
                    " (drafts and exports retained and counted, see diagnostics): "
                    f"{_NOTIFY_ERROR_TEXT}"
                )
            total_jobs = len(self.records)
            lead = "Retry complete: " if was_retry else "Batch complete: "
            self._set_status(
                f"{prefix}{lead}Total {total_jobs} jobs, "
                f"Generated {self.success_count}, failed: {failed}, "
                f"Stopped {stopped}, exported: {exported}, "
                f"Export failed {export_failed}. "
                f"No automatic retries.{suffix}{retry_note}{poll_note}{notify_note}",
                bool(
                    failed
                    or self.fatal_stop
                    or export_failed
                    or poll_errors
                    or notify_warnings
                ),
            )
            pair = getattr(self, "pair", None)
            done_hook = getattr(pair, "on_batch_done", None)
            if callable(done_hook):
                done_hook(self)

    def stop_after_current(self):
        if self.closed:
            return
        pair = getattr(self, "pair", None)
        handler = getattr(pair, "stop_after_current", None)
        if callable(handler) and handler(self):
            return
        if not self.busy:
            return
        self.stop_requested = True
        try:
            self.stop_button.configure(state="disabled")
        except tk.TclError:
            pass
        self._set_status("Stop requested. The current job will finish before the batch stops.")

    def _notify_materials_refreshed(self, jid=None, folder=None):
        page = getattr(self, "page", None)
        if page is None:
            return True
        failed = False
        if jid is not None:
            mark = getattr(page, "mark_material_exported", None)
            if callable(mark):
                try:
                    mark(jid, folder)
                except Exception:
                    failed = True
                    logger.warning(_WARN_NOTIFY)
                else:
                    return True
        refresh = getattr(page, "refresh_materials", None)
        if callable(refresh):
            try:
                refresh()
            except Exception:
                failed = True
                logger.warning(_WARN_NOTIFY)
            else:
                return not failed
        return not failed

    def _perform_export(self, rec, output_dir):
        module = application_export
        if module is None:
            module = importlib.import_module("application_export")
        detail = self._detail_for(rec)
        result = self._call_export(
            module,
            Path(self.snapshot_path),
            detail,
            rec["draft"],
            output_dir,
        )
        result = result if isinstance(result, Path) else Path(result)
        rec["export_path"] = result
        rec["export_error"] = ""
        self._update_row(rec["jid"])
        self._sync_review_window_export(rec["jid"], result)
        self._notify_materials_refreshed(rec["jid"], result)
        return result

    def _auto_export_record(self, rec):
        output_dir = self.output_dir
        if output_dir is None:
            out_text = self.output_var.get().strip()
            if not out_text:
                raise ValueError("Choose an output folder.")
            output_dir = Path(out_text).expanduser()
            if output_dir.exists() and not output_dir.is_dir():
                raise ValueError("Output path is not a directory.")
        return self._perform_export(rec, output_dir)

    def _exportable_records(self):
        return [
            self.records[jid]
            for jid in self.jids
            if self.records[jid].get("draft") is not None
            and self.records[jid].get("export_path") is None
        ]

    def _detail_for(self, rec):
        jid = rec["jid"]
        page = self.page
        db = getattr(page, "db", None)
        if db is not None and hasattr(db, "detail"):
            return db.detail(jid)
        if page is not None and hasattr(page, "detail"):
            return page.detail(jid)
        return copy.deepcopy(rec["job"])

    def _sync_review_window_export(self, jid, path):
        win = self._review_windows.get(jid)
        if win is None:
            return
        try:
            if not win.winfo_exists():
                return
            win.export_path = path
            win.export_status.configure(
                text=(
                    f"Automatically saved: {path}\n"
                    "Open the saved files. Existing exports will not be overwritten."
                ),
                foreground="#007666",
            )
            win._refresh_export_state()
        except (tk.TclError, AttributeError):
            pass

    def export_all_unverified(self):
        if (
            self.busy
            or self.exporting
            or self.closed
            or getattr(self, "_pair_locked", False)
        ):
            return
        records = self._exportable_records()
        if not records:
            self._set_status(
                "No successful drafts awaiting export. Existing files will not be overwritten. "
                "If export failed, change folders in Review and retry."
            )
            self._refresh_export_all_state()
            return
        out_text = self.output_var.get().strip()
        if not out_text:
            self._set_status("Export failed. Enter an output folder.", True)
            return
        try:
            output_dir = Path(out_text).expanduser()
            if output_dir.exists() and not output_dir.is_dir():
                raise ValueError("Output path is not a directory.")
        except (OSError, RuntimeError, ValueError):
            self._set_status("Invalid output folder. Select another.", True)
            return
        self.exporting = True
        self._refresh_confirm_state()
        self._refresh_export_all_state()
        self._refresh_review_state()
        self._refresh_retry_failed_state()
        exported_now = 0
        failures = []
        try:
            for rec in records:
                if self.closed:
                    break
                if rec.get("export_path") is not None:
                    continue
                jid = rec["jid"]
                self._set_status(f"Exporting drafts: {_job_title(rec['job'])}…")
                try:
                    self._perform_export(rec, output_dir)
                except Exception as exc:
                    message = str(exc) or type(exc).__name__
                    rec["export_error"] = message
                    rec["export_path"] = None
                    failures.append((jid, message))
                    self._update_row(jid)
                    continue
                exported_now += 1
            try:
                preferences.set_value(OUTPUT_PREF, str(output_dir))
            except Exception:
                pass
            self.output_dir = output_dir
        finally:
            self.exporting = False
            self._refresh_confirm_state()
            self._refresh_export_all_state()
            self._refresh_review_state()
            self._refresh_retry_failed_state()
        pending = sum(
            1
            for rec in self.records.values()
            if rec.get("draft") is not None
            and rec.get("export_path") is None
        )
        message = (
            f"Batch export complete. Exported {exported_now} Word files including drafts for review. "
            f"Remaining: {pending} not exported, failed: {len(failures)}."
        )
        if failures:
            jid, failure = failures[0]
            rec = self.records.get(jid)
            title = _job_title(rec["job"]) if rec else str(jid)
            message += f" First failure: {title}: {failure}"
        self._set_status(message, bool(failures or pending))

    export_pending = export_all_unverified

    def _on_review_exported(self, jid, path):
        if self.closed:
            return
        rec = self.records.get(jid)
        if rec is None:
            return
        result = path if isinstance(path, Path) else Path(path)
        if rec.get("export_path") is None:
            rec["export_path"] = result
            rec["export_error"] = ""
            self._update_row(jid)
        self._notify_materials_refreshed(jid, result)
        self._set_status(
            f"Exported: {_job_title(rec['job'])} → {rec['export_path']} (no duplicates or overwrites)",
            False,
        )
        self._refresh_export_all_state()
        self._refresh_review_state()
        self._refresh_retry_failed_state()

    def open_review(self, jid=None):
        if (
            self.closed
            or self.busy
            or self.exporting
            or getattr(self, "_pair_locked", False)
        ):
            return
        if jid is None:
            selection = self.tree.selection()
            if not selection:
                return
            jid = selection[0]
        rec = self.records.get(jid)
        if rec is None or rec.get("draft") is None:
            return
        existing = self._review_windows.get(jid)
        if existing is not None:
            try:
                if existing.winfo_exists():
                    existing.lift()
                    existing.focus_set()
                    return
            except tk.TclError:
                pass
            self._review_windows.pop(jid, None)
        try:
            review_kwargs = dict(
                model=self._selected_model(),
                rules_path=self.rules_snapshot_path,
                calls=self.calls,
                output_dir=self.output_var.get().strip() or None,
                initial_draft=rec["draft"],
                on_exported=lambda window, path, job_id=jid: self._on_review_exported(
                    job_id, path
                ),
            )
            if self.kind is not None:
                review_kwargs["kind"] = self.kind
            win = ApplicationWindow(
                self,
                jid,
                self.snapshot_path,
                rec["job"],
                **review_kwargs,
            )
        except (ValueError, tk.TclError) as exc:
            messagebox.showwarning("Cannot open review", str(exc), parent=self)
            return
        self._review_windows[jid] = win
        if rec.get("export_path") is not None:
            try:
                win.export_path = rec["export_path"]
                win.export_status.configure(
                    text=(
                        f"Exported: {rec['export_path']}\n"
                        "Already saved. Open the existing files. No duplicates or overwrites."
                    ),
                    foreground="#007666",
                )
                win._refresh_export_state()
            except (tk.TclError, AttributeError):
                pass
        elif rec.get("export_error"):
            try:
                button = getattr(win, "export_button", None)
                export_text = (
                    button.cget("text")
                    if button is not None
                    else f"Export {win._word_phrase()}"
                )
                win.export_status.configure(
                    text=(
                        f"Automatic export failed: {rec['export_error']}\n"
                        f"Draft retained. Change the output folder and click {export_text}Retry this export"
                        "(no generation or model call)."
                    ),
                    foreground="#b00020",
                )
                win._refresh_export_state()
            except (tk.TclError, AttributeError):
                pass

        def cleanup(event, job_id=jid, window=win):
            if getattr(event, "widget", None) is not window:
                return
            if self._review_windows.get(job_id) is window:
                self._review_windows.pop(job_id, None)

        try:
            win.bind("<Destroy>", cleanup, add="+")
        except tk.TclError:
            pass

    def _active_review_windows(self):
        active = []
        for win in list(getattr(self, "_review_windows", {}).values()):
            if win is None:
                continue
            try:
                exists = getattr(win, "winfo_exists", None)
                if callable(exists) and not exists():
                    continue
                checker = getattr(win, "has_active_work", None)
                if callable(checker):
                    busy = bool(checker())
                else:
                    busy = bool(
                        getattr(win, "busy", False)
                        or getattr(win, "exporting", False)
                    )
            except tk.TclError:
                continue
            if busy:
                active.append(win)
        return active

    def _raise_review_window(self, win):
        if win is None:
            return
        try:
            win.deiconify()
            win.lift()
            win.focus_set()
        except tk.TclError:
            return

    def _destroy_review_windows(self):
        for win in list(getattr(self, "_review_windows", {}).values()):
            try:
                if win.winfo_exists():
                    win.destroy()
            except tk.TclError:
                continue
        self._review_windows = {}

    def close(self):
        if self.closed:
            return
        if self.exporting:
            return
        active_reviews = self._active_review_windows()
        if active_reviews:
            self._raise_review_window(active_reviews[0])
            self._set_status(
                "Finish reviewing or exporting before closing the batch.", True
            )
            return
        pair = getattr(self, "pair", None)
        if pair is not None and not getattr(self, "_pair_closing", False):
            handler = getattr(pair, "request_close", None)
            if callable(handler):
                allowed = handler(self)
                if not allowed:
                    return
        has_unexported = any(
            rec.get("draft") is not None and rec.get("export_path") is None
            for rec in self.records.values()
        )
        if (self.busy or has_unexported) and not getattr(
            self, "_skip_close_prompt", False
        ):
            if not messagebox.askyesno(
                "Close batch",
                "Closing stops remaining jobs and discards unexported drafts"
                ". Saved files will remain. Close anyway?",
                parent=self,
            ):
                return
        self.stop_requested = True
        self.closed = True
        self._set_page_batch_active(False)
        self._destroy_review_windows()
        self._request_cleanup()
        try:
            self.destroy()
        except tk.TclError:
            pass

    def destroy(self):
        if self.exporting:
            return
        active_reviews = self._active_review_windows()
        if active_reviews:
            self._raise_review_window(active_reviews[0])
            return
        self.closed = True
        self.stop_requested = True
        self._set_page_batch_active(False)
        self._destroy_review_windows()
        self._request_cleanup()
        try:
            super().destroy()
        except tk.TclError:
            pass
        pair = getattr(self, "pair", None)
        if pair is not None and not getattr(self, "_pair_closing", False):
            handler = getattr(pair, "on_batch_destroyed", None)
            if callable(handler):
                try:
                    handler(self)
                except Exception:
                    logger.warning(_WARN_PAIR_CLOSE)

    def _request_cleanup(self):
        with self._temp_lock:
            if self._worker_alive:
                self._cleanup_pending = True
                return
            self._cleanup_pending = False
        self._cleanup_temp()

    def _cleanup_temp(self):
        with self._temp_lock:
            temp = getattr(self, "_temp", None)
            self._temp = None
        if temp is not None:
            try:
                temp.cleanup()
            except OSError:
                pass
