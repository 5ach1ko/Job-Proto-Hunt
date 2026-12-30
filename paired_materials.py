"""Linked resume + cover batch generation built on two BatchWindow instances."""
from pathlib import Path
import logging
import threading
import tkinter as tk
from tkinter import messagebox, ttk

from application_ui import DEFAULT_MODEL, MODEL_CHOICES
from batch_materials import BatchWindow, _is_quota_error

logger = logging.getLogger(__name__)
_WARN_RESUME = "paired_materials: unexpected exception while starting resume batch"
_WARN_COVER = "paired_materials: unexpected exception while starting cover batch"
_WARN_MIXED = "paired_materials: unexpected exception while finishing mixed batch"
_WARN_REFRESH = "paired_materials: unexpected exception while refreshing owner materials"
_ACTIVE = frozenset({
    "starting_resume", "resume_running", "validating_cover", "starting_cover",
    "cover_running", "starting_mixed", "mixed_running",
})
_AUTH = ("401", "403", "unauthorized", "unauthenticated", "authentication", "authenticate", "invalid api key",
         "invalid_api_key", "api key", "api_key", "forbidden", "permission denied", "token",
         "invalid key", "Authorization", "Authentication", "Sign-in status", "Session expired", "Not signed in")

def _blocking(message):
    return bool(message) and (_is_quota_error(message) or any(h.casefold() in str(message).casefold() for h in _AUTH))

def _close_windows(*wins):
    pending = [w for w in wins if w is not None and not w.closed]
    for w in pending: w._pair_closing, w._skip_close_prompt, w._pair_locked = True, True, False
    if not pending: return
    try: pending[0].close()
    finally:
        for w in pending[1:]:
            if not w.closed: w.close()

class PairedMaterials:
    """Coordinates two independent BatchWindow instances as one linked pair."""
    def __init__(self, owner, resume_window, cover_window, model=None, cover_model=None):
        self.owner, self.resume, self.cover = owner, resume_window, cover_window
        self.windows = {"resume": resume_window, "cover": cover_window}
        self.calls_per_job = resume_window.calls + cover_window.calls
        self._phase, self._closing, self._starting_win = "idle", False, None
        self._starting_wins = set()
        self._active_kind, self._confirming, self._pair_mode = "resume", False, True
        self._syncing_output = False
        self._mixed_pending, self._mixed_errors = set(), []
        self._stop_requested = False
        self._export_lock = threading.RLock()
        self._traces, self._buttons, self._notices, self._native = [], {}, [], {}
        self._install(model, cover_model)

    def _other(self, win):
        return self.cover if win is self.resume else self.resume if win is self.cover else None

    def _visible(self):
        win = self.windows.get(self._active_kind)
        return win if win is not None and not win.closed else next((w for w in (self.resume, self.cover) if w is not None and not w.closed), None)

    def raise_visible(self):
        target = self._visible()
        if target is None: return False
        try:
            target.deiconify(); target.lift(); target.focus_set()
        except tk.TclError:
            return False
        return True

    def _model_from_window(self, win):
        var = getattr(win, "model_var", None)
        if var is not None:
            try:
                value = var.get()
            except tk.TclError:
                return ""
            return value if isinstance(value, str) else ""
        value = getattr(win, "model", None)
        return value if isinstance(value, str) else ""

    def _summary_models(self):
        resume_model = self._model_from_window(self.resume) or getattr(self.resume, "model", DEFAULT_MODEL)
        cover_model = self._model_from_window(self.cover) or getattr(self.cover, "model", DEFAULT_MODEL)
        return resume_model, cover_model

    def _provider_desc(self, model):
        return "ChatGPT Account quota" if model == "Codex" else "DeepSeek Official API"

    def _mode_text(self, resume_model, cover_model):
        if resume_model == cover_model:
            return "Sequential (same provider: resumes first, then recheck and start letters)"
        return (
            "Parallel (different providers with independent quotas and failures. "
            "Stop finishes the current job in each queue)"
        )

    def _refresh_pair_summary(self):
        if self._closing or not self._pair_mode: return
        resume_model, cover_model = self._summary_models()
        jobs = len(self.resume.records)
        same = resume_model == cover_model
        self._notices_set(f"Total {jobs} jobs · Resume {resume_model} · Cover letter {cover_model} · {'Sequential' if same else 'Parallel'}")
        if self._phase != "idle": return
        try:
            output_text = self.resume.output_var.get().strip() or "Not selected"
        except tk.TclError:
            output_text = "Not selected"
        text = (
            f"Nothing sent. Total: {jobs} jobs. Resume model: {resume_model}, Letter model {cover_model}; "
            f"Mode: {self._mode_text(resume_model, cover_model)}; "
            f"per job {self.calls_per_job} calls, total: {self.calls_per_job * jobs} calls. Shared folder: {output_text}; Offline until confirmed."
        )
        self._status_set(text)

    def _confirm_message(self, resume_model, cover_model):
        jobs = len(self.resume.records)
        try:
            output_text = self.resume.output_var.get().strip() or "Not selected"
        except tk.TclError:
            output_text = "Not selected"
        resume_cost = self.resume._cost_text(resume_model, jobs)
        cover_cost = self.cover._cost_text(cover_model, jobs)
        if resume_model == cover_model:
            mode = (
                "Sequential: one provider. Resumes first, then validate and start letters. "
                "Stopping or a balance or sign-in error blocks the next stage."
            )
        else:
            mode = (
                "Parallel: separate providers run together. "
                "Billing, quotas and failures are separate. Stop finishes each current job. "
                "No switching models."
            )
        return "\n".join((
            f"Resume model: {resume_model}({self._provider_desc(resume_model)})",
            f"Cover letter model: {cover_model}({self._provider_desc(cover_model)})",
            f"Mode: {mode}",
            f"Jobs: {jobs}",
            f"Estimated calls for resumes: {jobs * self.resume.calls}, letters: {jobs * self.cover.calls}, total: {self.calls_per_job * jobs} times",
            f"Shared output folder: {output_text}",
            f"Resume cost: {resume_cost}",
            f"Cover letter cost: {cover_cost}",
            "Only confirmation starts calls. Charges may apply. Generate both documents?",
        ))

    def _install(self, model, cover_model=None):
        if model is None:
            initial = self.resume._selected_model()
        else:
            initial = model if model in MODEL_CHOICES else DEFAULT_MODEL
        if cover_model is None:
            cover_initial = self.cover._selected_model() if model is None else initial
        else:
            cover_initial = cover_model if cover_model in MODEL_CHOICES else DEFAULT_MODEL
        jobs = len(self.resume.records)
        for win, win_model in ((self.resume, initial), (self.cover, cover_initial)):
            win.pair, win._pair_locked, win._pair_closing, win._skip_close_prompt = self, False, False, False
            win._pair_export_lock = self._export_lock
            if win.model_var.get() != win_model: win.model_var.set(win_model)
            win.model = win_model
            self._native[win] = win.confirm_button.cget("text")
            win.confirm_button.configure(text=f"Generate both ({jobs} jobs, {self.calls_per_job * jobs} calls)", command=self.confirm_pair)
            self._traces.append((win.model_var, win.model_var.trace_add("write", lambda *_a, s=win: self._on_model_changed(s))))
            self._traces.append((win.output_var, win.output_var.trace_add("write", lambda *_a, s=win: self._sync_output(s))))
            self._build_row(win)
        if self.cover.output_var.get() != self.resume.output_var.get():
            self.cover.output_var.set(self.resume.output_var.get())
        self._refresh_pair_summary()
        self.show_kind("resume", initial=True)

    def _build_row(self, win):
        row = win.model_row
        ttk.Separator(row, orient="vertical").pack(side="left", fill="y", padx=(10, 6))
        ttk.Label(row, text="Preview").pack(side="left")
        buttons = {}
        for kind, label in (("resume", "Resume"), ("cover", "Cover letter")):
            button = ttk.Button(row, text=label, width=7, command=lambda v=kind: self.show_kind(v))
            button.pack(side="left", padx=(4, 0)); buttons[kind] = button
        self._buttons[win] = buttons
        ttk.Separator(row, orient="vertical").pack(side="left", fill="y", padx=(10, 6))
        notice = ttk.Label(row, text=""); notice.pack(side="left"); self._notices.append(notice)

    def _on_model_changed(self, source):
        if self._closing: return
        self._refresh_pair_summary()

    def _sync_output(self, source):
        if self._syncing_output or self._closing: return
        try:
            value = source.output_var.get()
        except tk.TclError:
            return
        self._syncing_output = True
        try:
            for win in (self.resume, self.cover):
                if win is not source and win.output_var.get() != value: win.output_var.set(value)
        finally:
            self._syncing_output = False
        self._refresh_pair_summary()

    def _cleanup_traces(self):
        traces, self._traces = self._traces, []
        for var, token in traces:
            try: var.trace_remove("write", token)
            except tk.TclError: continue

    def _notices_set(self, text):
        for notice in self._notices:
            try: notice.configure(text=text)
            except tk.TclError: continue

    def _status_set(self, text, error=False):
        for win in (self.resume, self.cover):
            if win is not None and not win.closed: win._set_status(text, error)

    def _update_buttons(self):
        labels = {"resume": "Resume", "cover": "Cover letter"}
        for buttons in self._buttons.values():
            for kind, button in buttons.items():
                try: button.configure(text=("● " if kind == self._active_kind else "") + labels[kind])
                except tk.TclError: continue

    def _ready(self):
        if self._closing or self._phase != "idle": return False
        for win in (self.resume, self.cover):
            if win.closed or win.busy or win.started or win.exporting or win._pair_locked or win._worker_alive: return False
            if win.rules_error or not win.rules_text.strip(): return False
        return True

    def confirm_ready(self, win):
        return self._ready() if self._pair_mode else True

    def on_confirm_state_changed(self, source):
        if self._closing or not self._pair_mode: return
        state = "normal" if self._ready() else "disabled"
        for win in (self.resume, self.cover):
            if win is not None and not win.closed:
                try: win.confirm_button.configure(state=state)
                except tk.TclError: continue

    def can_start(self, win):
        if self._closing or win.closed: return False
        if self._phase == "starting_mixed" and win in self._starting_wins: return True
        if self._starting_win is win and self._phase in ("starting_resume", "starting_cover"): return True
        if self._phase in _ACTIVE or self._phase == "closing" or win._pair_locked: return False
        other = self._other(win)
        return other is None or (not other.closed and not (other.busy or other.exporting or other._worker_alive or other._retry_confirming))

    def show_kind(self, kind, initial=False):
        target = None if self._closing else self.windows.get(kind)
        if target is None or target.closed: return
        old = self.windows.get(self._active_kind)
        if old is target and not initial: return
        geometry = None
        if old is not None and old is not target and not old.closed:
            try:
                geometry = old.winfo_geometry()
                old.withdraw()
            except tk.TclError: geometry = None
        self._active_kind = kind
        try:
            if geometry: target.geometry(geometry)
            target.deiconify(); target.lift(); target.focus_set()
        except tk.TclError: return
        self._update_buttons()

    def _refresh_stop_buttons(self):
        mixed = self._phase in ("starting_mixed", "mixed_running")
        any_running = any(
            win is not None and not win.closed and win.busy
            for win in (self.resume, self.cover)
        )
        for win in (self.resume, self.cover):
            if win is None or win.closed: continue
            try:
                if not win.stop_button.winfo_exists(): continue
                if not self._pair_mode or self._closing or self._stop_requested:
                    enabled = False
                elif mixed:
                    enabled = any_running
                else:
                    enabled = bool(win.busy)
                win.stop_button.configure(state="normal" if enabled else "disabled")
            except tk.TclError:
                continue

    def _set_locked(self, locked):
        for win in (self.resume, self.cover):
            if win is not None and not win.closed:
                win._pair_locked = bool(locked); win._set_busy_widgets(win.busy)
        self._refresh_stop_buttons()

    def _validate_shared(self):
        resume_model = self._model_from_window(self.resume)
        cover_model = self._model_from_window(self.cover)
        if resume_model not in MODEL_CHOICES: return "Choose a valid resume model."
        if cover_model not in MODEL_CHOICES: return "Choose a valid cover letter model."
        self.resume.model, self.cover.model = resume_model, cover_model
        if resume_model != "Codex" or cover_model != "Codex":
            try: key = self.resume.page.model_key()
            except (AttributeError, tk.TclError): key = ""
            if not isinstance(key, str) or not key.strip(): return "Enter a key under Models & location and retry."
        text = self.resume.output_var.get().strip()
        if not text: return "Choose an output folder."
        if self.cover.output_var.get().strip() != text: self.cover.output_var.set(text)
        try:
            output_dir = Path(text).expanduser()
            if output_dir.exists() and not output_dir.is_dir(): return "Output path is not a folder. Choose another."
        except (OSError, RuntimeError, ValueError): return "Invalid output folder. Choose another."
        self.resume.output_dir = self.cover.output_dir = output_dir
        return ""

    def _prepare(self, win):
        if win is None or win.closed: return "Window closed. Cannot continue."
        error = win._validate_live_jobs()
        if error: return error
        text = win._read_rules_box()
        win.rules_text, win.rules_error = text, win._validate_rules_text(text)
        win._update_contact_warning()
        if win.rules_error or not str(text).strip():
            message = win.rules_error or "Rules cannot be empty."
            win.rules_status.configure(text="Batch rules unavailable: " + message)
            return f"{win._material_name()} Rules unavailable: {message} Correct or reselect the rules before sending."
        try: win.rules_snapshot_path.write_text(text, encoding="utf-8")
        except OSError: return f"Cannot create {win._material_name()} rules snapshot. Close and retry."
        win._refresh_rules_controls(); win._refresh_confirm_state()
        return ""

    def _precheck(self):
        if self._closing: return "Window closing. Cannot start."
        if self._phase != "idle": return "Paired task running. Wait until it finishes."
        for win in (self.resume, self.cover):
            if win is None or win.closed: return "Reopen the paired window and retry."
            if win._pair_locked: return "Window locked until the current task finishes."
            if win.busy or win.exporting or win._worker_alive or win._retry_confirming: return "Wait for existing tasks before confirming."
            if win.started: return "Already started. Retry failed or pending documents in their individual windows."
        return ""

    def _recover_start(self, win):
        if win is None or getattr(win, "closed", False): return
        if getattr(win, "_worker_alive", False): return
        if not (getattr(win, "busy", False) or getattr(win, "started", False)): return
        win.busy = False
        if getattr(win, "started", False): win.started = win.retry_mode = False
        win._set_busy_widgets(False)

    def _prestart_error(self, message):
        if self._closing: return
        jobs = len(self.resume.records)
        self._notices_set(f"Total {jobs} jobs · Total: {self.calls_per_job * jobs} calls"); self._status_set(message, True)
        for win in (self.resume, self.cover):
            if win is not None and not win.closed: win._refresh_confirm_state()

    def _window_status_text(self, win):
        if win is None: return ""
        try:
            return str(win.status.cget("text") or "").strip()
        except (AttributeError, tk.TclError):
            return ""

    def confirm_pair(self, *args):
        if self._closing or self._confirming: return
        self._confirming = True
        try:
            if self._phase != "idle": return
            for error in (self._precheck(), self._validate_shared()):
                if error: return self._prestart_error(error)
            planned_rules = []
            for win in (self.resume, self.cover):
                error = self._prepare(win)
                if error: return self._prestart_error(error)
                planned_rules.append((win, win.rules_text))
            if self._closing: return
            resume_model = self._model_from_window(self.resume)
            cover_model = self._model_from_window(self.cover)
            if resume_model not in MODEL_CHOICES or cover_model not in MODEL_CHOICES:
                return self._prestart_error("Select a valid generation model.")
            output_text = self.resume.output_var.get().strip()
            planned = (resume_model, cover_model, output_text)
            parent = self._visible()
            options = {"parent": parent} if parent is not None else {}
            if not messagebox.askokcancel(
                "Confirm paired generation",
                self._confirm_message(resume_model, cover_model),
                **options,
            ):
                self._refresh_pair_summary()
                self._status_set("Cancelled. Nothing sent.")
                return
            if self._closing: return
            for error in (self._precheck(), self._validate_shared()):
                if error: return self._prestart_error(error)
            current = (
                self._model_from_window(self.resume),
                self._model_from_window(self.cover),
                self.resume.output_var.get().strip(),
            )
            if current != planned:
                return self._prestart_error("Settings changed. Check models and output folder again.")
            for win, confirmed_rules in planned_rules:
                if win.closed:
                    return self._prestart_error("Window closed. Cannot start paired generation.")
                if win._read_rules_box() != confirmed_rules:
                    return self._prestart_error("Settings changed. Check models and output folder again.")
                error = win._validate_live_jobs()
                if error:
                    return self._prestart_error(error)
            self._stop_requested = False
            if resume_model == cover_model:
                self._launch_serial()
            else:
                self._launch_mixed()
        finally:
            self._confirming = False

    def _launch_serial(self):
        self._phase, self._starting_win = "starting_resume", self.resume
        try:
            self.resume.confirm()
            started = bool(self.resume.started and (self.resume.busy or self.resume._worker_alive))
        except Exception:
            logger.warning(_WARN_RESUME); self._recover_start(self.resume); self._phase = "idle"
            return self._prestart_error("Cannot start resumes. Letters not started. Check the resume window.")
        finally: self._starting_win = None
        if not started:
            self._recover_start(self.resume); self._phase = "idle"
            return self._prestart_error("Resume validation failed. Check jobs and rules in the resume window.")
        self._phase = "resume_running"; self._set_locked(True); self._notices_set("Pair: generating resumes")
        self.show_kind("resume")
        self.cover._set_status("Waiting for resumes. Jobs and rules will be rechecked before letters start. Nothing sent yet.")

    def _start_mixed_window(self, win, warning):
        try:
            win.confirm()
        except Exception:
            logger.warning(warning)
            if not getattr(win, "_worker_alive", False):
                self._recover_start(win)
                return False, "exception"
            return True, ""
        running = bool(
            getattr(win, "_worker_alive", False)
            or (getattr(win, "started", False) and getattr(win, "busy", False))
        )
        if not running:
            self._recover_start(win)
            return False, "not_started"
        return True, ""

    def _launch_mixed(self):
        self._phase = "starting_mixed"
        self._starting_wins = {self.resume, self.cover}
        self._mixed_pending, self._mixed_errors = set(), []
        self._set_locked(True)
        resume_ok, _resume_error = self._start_mixed_window(self.resume, _WARN_RESUME)
        if not resume_ok:
            self._starting_wins.clear()
            self._set_locked(False)
            self._phase = "idle"
            return self._prestart_error("Cannot start resumes. Check the resume window.")
        self._mixed_pending.add(self.resume)
        cover_ok, cover_error = self._start_mixed_window(self.cover, _WARN_COVER)
        if cover_ok:
            self._mixed_pending.add(self.cover)
        else:
            detail = self._window_status_text(self.cover)
            if cover_error == "not_started" and detail:
                message = "Cannot start cover letters: " + detail
            else:
                message = "Cannot start letters. Check the cover letter window."
            self._mixed_errors.append((message, [self.cover]))
            if not self.cover.closed:
                self.cover._set_status(message, True)
        self._starting_wins.clear()
        self._phase = "mixed_running"
        self._refresh_mixed_notices()
        self._refresh_stop_buttons()

    def _refresh_mixed_notices(self):
        if self._phase != "mixed_running" or self._closing: return
        resume_pending = self.resume in self._mixed_pending
        cover_pending = self.cover in self._mixed_pending
        if resume_pending and cover_pending:
            text = "Pair: generating resumes and letters"
        elif resume_pending:
            ended = "Finished" if self.cover.started else "Could not start"
            text = f"Pair: resumes running (letters {ended})"
        elif cover_pending:
            ended = "Finished" if self.resume.started else "Could not start"
            text = f"Pair: letters running (resumes {ended})"
        else:
            return
        self._notices_set(text)

    def _resume_reason(self):
        resume = self.resume
        if self._closing or resume.closed: return "Window closed. Letters not started."
        if resume.stop_requested: return "Resumes stopped as requested. Letters not started."
        if resume.fatal_stop:
            message = str(getattr(resume, "fatal_message", "") or "").strip()
            return (f"Resumes stopped ({message}), Letters not started." if message
                    else "Resumes stopped. Letters not started.")
        if resume.busy or resume.exporting: return "Resumes unfinished. Letters not started."
        if resume._worker_alive: return "Resume worker active. Letters not started."
        if resume._poll_failure_count() > 0: return "Resume status error. Letters not started."
        for rec in resume.records.values():
            status = str(rec.get("status") or "")
            if (status == "Failed" or status.startswith("Stopped")) and _blocking(rec.get("error")):
                return f"Resume balance, quota or authentication error ({rec.get('error')}), Letters not started."
        if _blocking(resume.last_error): return f"Resume balance, quota or authentication error ({resume.last_error}), Letters not started."
        return ""

    def _after_resume(self):
        if self._closing: return
        reason = self._resume_reason()
        if reason: return self._finish(reason)
        cover = self.cover
        if cover.closed: return self._finish("Letter window closed. Letters not started.")
        if cover.started or cover.busy or cover.exporting or cover._worker_alive: return self._finish("Letter window changed. Letters not started.")
        if self.resume._worker_alive: return self._finish("Resume worker unfinished. Letters not started.")
        self._phase = "validating_cover"; self._notices_set("Pair: checking letters")
        error = self._validate_shared() or self._prepare(cover)
        if error: return self._finish("Letters not started: " + error)
        if self._closing or cover.closed: return self._finish("Window closed. Letters not started.")
        self._phase, self._starting_win = "starting_cover", cover
        try:
            cover.confirm()
            started = bool(cover.started and (cover.busy or cover._worker_alive))
        except Exception:
            logger.warning(_WARN_COVER); self._recover_start(cover); self._phase = "cover_running"
            return self._finish("Could not start letters automatically.")
        finally: self._starting_win = None
        if not started:
            detail = self._window_status_text(cover); self._recover_start(cover); self._phase = "cover_running"
            return self._finish("Letters not started. Validation failed or window changed." + (" " + detail if detail else ""))
        self._phase = "cover_running"; self._set_locked(True); self._notices_set("Pair: generating letters")
        self.show_kind("cover")

    def _window_stopped(self, win):
        if win is None: return False
        if getattr(win, "stop_requested", False) or getattr(win, "fatal_stop", False): return True
        records = getattr(win, "records", {}) or {}
        return any(isinstance(rec, dict) and str(rec.get("status") or "").startswith("Stopped")
                   for rec in records.values())

    def _window_progress(self, label, win):
        records = getattr(win, "records", {}) or {} if win is not None else {}
        total = len(records)
        try: success = int(getattr(win, "success_count", 0) or 0)
        except (TypeError, ValueError): success = 0
        note = ""
        if win is not None and getattr(win, "fatal_stop", False):
            message = str(getattr(win, "fatal_message", "") or "").strip()
            note = f" (fatal error: {message})" if message else " (fatal error)"
        elif self._window_stopped(win):
            note = " (stopped)"
        return f"{label} {success}/{total}{note}"

    def _pair_progress(self):
        return " · ".join((self._window_progress("Resume", self.resume),
                           self._window_progress("Cover letter", self.cover)))

    def _refresh_owner_materials(self):
        page = getattr(self.owner, "page", None)
        for target in (page, self.owner):
            refresh = getattr(target, "refresh_materials", None) if target is not None else None
            if callable(refresh):
                try: refresh()
                except Exception: logger.warning(_WARN_REFRESH)
                break

    def _finish(self, aborted_reason="", aborted_windows=None):
        if self._phase == "closing" or self._closing: return
        self._phase, self._starting_win = "idle", None
        self._starting_wins.clear()
        self._mixed_pending, self._mixed_errors = set(), []
        if self._pair_mode:
            self._pair_mode = False
            for win in (self.resume, self.cover):
                if win is not None and not win.closed:
                    try: win.confirm_button.configure(text=self._native[win], command=win.confirm)
                    except tk.TclError: continue
        self._set_locked(False)
        progress = self._pair_progress()
        if aborted_reason:
            self._notices_set("Pair stopped · " + progress)
            if aborted_windows is None:
                if self._window_stopped(self.cover):
                    for win in (self.resume, self.cover):
                        if win is not None and not win.closed and win is not self.cover:
                            win._set_status(aborted_reason, True)
                else:
                    self._status_set(aborted_reason, True)
            else:
                for win in aborted_windows:
                    if win is not None and not win.closed: win._set_status(aborted_reason, True)
        else:
            stopped = self._window_stopped(self.resume) or self._window_stopped(self.cover)
            self._notices_set(("Pair stopped · " if stopped else "Pair complete · ") + progress)
        self._stop_requested = False
        self._refresh_stop_buttons()

    def _settle_mixed(self, refresh=False):
        errors = list(self._mixed_errors)
        self._mixed_errors = []
        if errors:
            reason = errors[0][0]
            targets = []
            for _, windows in errors:
                for win in windows:
                    if win not in targets: targets.append(win)
            self._finish(reason, aborted_windows=targets)
        else:
            self._finish()
        if refresh: self._refresh_owner_materials()

    def stop_after_current(self, source=None):
        if self._closing or not self._pair_mode: return False
        if self._phase not in _ACTIVE: return False
        mixed = self._phase in ("starting_mixed", "mixed_running")
        if mixed:
            targets = [win for win in (self.resume, self.cover) if win is not None and not win.closed]
        else:
            targets = [win for win in (self.resume, self.cover) if win is not None and not win.closed and win.busy]
        if not targets: return False
        self._stop_requested = True
        for win in targets:
            win.stop_requested = True
            try: win.stop_button.configure(state="disabled")
            except tk.TclError: continue
            if win.busy:
                win._set_status("Stop requested. The current job will finish before the batch stops.")
        self._notices_set("Pair: stopping after current job" if not mixed else "Stopping both queues after their current jobs")
        return True

    def on_batch_done(self, win):
        if self._closing: return
        if win is self.resume and self._phase == "resume_running":
            try: self._after_resume()
            except Exception:
                self._phase = "resume_running"; self._finish("Pair cleanup failed. Letters not started."); raise
        elif win is self.cover and self._phase == "cover_running":
            try:
                self._finish()
                self._refresh_owner_materials()
            except Exception:
                self._phase = "cover_running"; self._finish("Letter cleanup failed. Review results manually."); raise
        elif self._phase == "mixed_running" and win in self._mixed_pending:
            try:
                self._mixed_pending.discard(win)
                if self._mixed_pending:
                    self._refresh_mixed_notices()
                    self._refresh_stop_buttons()
                    return
                self._settle_mixed(refresh=True)
            except Exception:
                logger.warning(_WARN_MIXED)
                if self._phase == "mixed_running":
                    self._finish("Parallel cleanup failed. Review results manually.")
                raise

    def on_batch_recovered(self, win):
        if self._closing: return
        if win is self.resume and self._phase == "resume_running":
            self._finish("Resume status restored. Letters not started.")
        elif win is self.cover and self._phase == "cover_running":
            self._finish("Letter status restored. Review results manually.")
        elif self._phase == "mixed_running" and win in self._mixed_pending:
            self._mixed_pending.discard(win)
            message = ("Resume status restored. Review results manually."
                       if win is self.resume else "Letter status restored. Review results manually.")
            self._mixed_errors.append((message, [win]))
            if self._mixed_pending:
                self._refresh_mixed_notices()
                self._refresh_stop_buttons()
                return
            self._settle_mixed(refresh=False)

    def request_close(self, source):
        if self._closing: return False
        wins = [w for w in (self.resume, self.cover) if w is not None and not w.closed]
        if any(w.exporting for w in wins):
            return False
        for win in wins:
            finder = getattr(win, "_active_review_windows", None)
            active = finder() if callable(finder) else []
            if active:
                raiser = getattr(win, "_raise_review_window", None)
                if callable(raiser): raiser(active[0])
                return False
        busy = any(w.busy or w.exporting or w._worker_alive for w in wins)
        unexported = any(rec.get("draft") is not None and rec.get("export_path") is None for w in wins for rec in w.records.values())
        parent = source if source is not None and not source.closed else self._visible()
        if (busy or unexported) and not messagebox.askyesno(
            "Close paired generation",
            "Closing stops subsequent work and discards unexported drafts"
            ". Exported files remain. Close both windows?",
            parent=parent,
        ): return False
        self._closing, self._phase, self._starting_win = True, "closing", None
        self._starting_wins.clear()
        try: _close_windows(self.resume, self.cover)
        finally: self._cleanup_traces()
        return False

    def close(self):
        if (source := self._visible()) is not None: self.request_close(source)

    def on_batch_destroyed(self, win):
        if self._closing: return
        other = self._other(win)
        if other is not None and not other.closed:
            finder = getattr(other, "_active_review_windows", None)
            active = finder() if callable(finder) else []
            if active:
                raiser = getattr(other, "_raise_review_window", None)
                if callable(raiser): raiser(active[0])
                return
        self._closing, self._phase, self._starting_win = True, "closing", None
        self._starting_wins.clear()
        try: _close_windows(self._other(win))
        finally: self._cleanup_traces()

def open_pair(owner, jids, jobs, specs, model, cover_model=None, *, calls=1):
    """Open linked resume + cover BatchWindow instances; same provider runs serially, different providers run in parallel."""
    if not isinstance(specs, dict): raise ValueError("Resume and cover letter templates required.")
    parsed = {}
    for kind, label in (("resume", "Resume"), ("cover", "Cover letter")):
        spec = specs.get(kind)
        if not isinstance(spec, (tuple, list)) or len(spec) != 3:
            raise ValueError(f"Missing valid {label} template settings (file, text and rules).")
        prototype, text, rules = spec
        try: prototype = Path(prototype).expanduser()
        except (OSError, RuntimeError, TypeError, ValueError):
            raise ValueError("Select a valid DOCX cover letter template." if kind == "cover" else "Select a valid DOCX resume.") from None
        if not isinstance(text, str) or not text.strip(): raise ValueError(f"{label} Cannot generate from empty text.")
        if rules is not None:
            try: rules = Path(rules).expanduser()
            except (OSError, RuntimeError, TypeError, ValueError):
                raise ValueError(f"{label} Invalid rules path. Choose the file again.") from None
        parsed[kind] = (prototype, text, rules)
    initial = model if model in MODEL_CHOICES else DEFAULT_MODEL
    if cover_model is None:
        cover_initial = initial
    else:
        cover_initial = cover_model if cover_model in MODEL_CHOICES else DEFAULT_MODEL
    jids_list, jobs_list, resume_window, cover_window = list(jids), list(jobs), None, None
    try:
        prototype, text, rules = parsed["resume"]
        resume_window = BatchWindow(owner, jids_list, jobs_list, prototype, text, rules_path=rules, kind="resume", model=initial, calls=calls)
        resume_window.withdraw()
        prototype, text, rules = parsed["cover"]
        cover_window = BatchWindow(owner, jids_list, jobs_list, prototype, text, rules_path=rules, kind="cover", model=cover_initial, calls=calls)
        cover_window.withdraw()
        return PairedMaterials(owner, resume_window, cover_window, initial, cover_initial)
    except BaseException:
        _close_windows(cover_window, resume_window)
        raise
