"""English preview, generation and Word export for job application materials."""
from pathlib import Path
import importlib
import queue
import re
import shutil
import tempfile
import threading
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from tkinter.scrolledtext import ScrolledText

import core
import job_fit
import resume_draft
import skill_match
from pdf_ui import PdfConvertDialog
import preferences

try:
    import application_export
except ImportError:
    application_export = None


DEFAULT_RULES = Path(__file__).resolve().parent / "prompts" / "application.md"
DEFAULT_RULES_PATH = DEFAULT_RULES
DEFAULT_OUTPUT_DIR = Path.home() / "Documents" / "Application documents"
RULES_PREF = "application_rules_path"
COVER_RULES_PREF = "cover_rules_path"
OUTPUT_PREF = "application_output_dir"
MODEL_CHOICES = ("DeepSeek", "Codex")
DEFAULT_MODEL = "DeepSeek"


def normalize_kind(kind):
    return kind if kind in ("resume", "cover") else None


def rules_preference(kind):
    return COVER_RULES_PREF if normalize_kind(kind) == "cover" else RULES_PREF


def material_name(kind):
    kind = normalize_kind(kind)
    if kind == "resume":
        return "Resume"
    if kind == "cover":
        return "Cover letter"
    return "Application documents"

_CONTACT_RE = re.compile(
    r"(?i)https?://\S+|www\.\S+|(?<![\w.+-])[\w.+-]+@[\w.-]+\.[a-z]{2,}|(?<!\w)\+?\d(?:[\d ()-]{6,}\d)(?!\w)"
)
_NUMBER_RE = re.compile(
    r"(?<![A-Za-z0-9.])(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:\s*[%％])?(?![A-Za-z0-9])"
)


def _number_tokens(text):
    tokens = []
    for match in _NUMBER_RE.finditer(str(text or "")):
        display = re.sub(r"\s+", "", match.group(0).strip()).replace("％", "%")
        if display:
            tokens.append((display, display.replace(",", "")))
    return tokens


def _new_number_tokens(generated, source):
    source_keys = {key for _, key in _number_tokens(source)}
    result = []
    seen = set()
    for display, key in _number_tokens(generated):
        if key in source_keys or key in seen:
            continue
        seen.add(key)
        result.append(display)
    return result


def new_content_items(draft, resume_snapshot):
    tailored = draft.get("tailored_resume", "") if isinstance(draft, dict) else ""
    cover = draft.get("cover_letter", "") if isinstance(draft, dict) else ""
    generated = str(tailored or "") + "\n" + str(cover or "")
    result = skill_match.match_skills(generated, resume_snapshot)
    missing = result.get("missing", []) if isinstance(result, dict) else []
    skills = []
    for entry in missing if isinstance(missing, list) else []:
        name = entry.get("name") if isinstance(entry, dict) else entry
        name = str(name or "").strip()
        if name and name not in skills:
            skills.append(name)
    numbers = []
    percentages = []
    for token in _new_number_tokens(generated, resume_snapshot):
        target = percentages if token.endswith("%") else numbers
        if token not in target:
            target.append(token)
    return skills, numbers, percentages


def verification_items_for(draft, resume_snapshot):
    skills, numbers, percentages = new_content_items(draft, resume_snapshot)
    items = (
        [f"Technical skills: {name}" for name in skills]
        + [f"Numbers: {value}" for value in numbers]
        + [f"Percentages: {value}" for value in percentages]
    )
    return skills, numbers, percentages, items


def contact_status(*texts, service="DeepSeek Official API"):
    combined = "\n".join(str(text or "") for text in texts)
    hits = _CONTACT_RE.findall(combined)
    if hits:
        message = (
            f"Privacy warning: found {len(hits)} possible contact details (email, phone or link). "
            "Review personal data before sending."
        )
    else:
        message = (
            "The request may contain names, phone numbers, emails or addresses. "
            f"Check before sending to {service}."
        )
    return len(hits), message


def model_cost_text(model, job_count=1, kind=None, *, calls=1):
    count = max(0, int(job_count))
    name = material_name(kind)
    mode = "Two calls (extract job terms, then write)" if calls == 2 else "One call"
    text = f"Calls per document: {mode}. Total {count * calls} model calls ({name})."
    if "codex" in str(model).lower():
        text += " Uses your ChatGPT allowance. No DeepSeek balance check, retry or fallback."
    else:
        text += " Checks your balance and incurs charges. No automatic retry or fallback."
    return text


def generate_with_model(model, key, jd, resume, rules_path, kind=None, *, calls=1):
    kind = normalize_kind(kind)
    options = resume_draft.generation_options(kind, calls)
    if str(model) == "Codex":
        try:
            from codex_provider import codex_generate
        except ImportError:
            raise core.ApiError(
                "Cannot load codex_provider. Check your installation."
            ) from None
        return codex_generate(jd, resume, rules_path, **options)
    return resume_draft.deepseek_generate(key, jd, resume, rules_path, **options)


def _set_text(box, text):
    box.configure(state="normal")
    box.delete("1.0", "end")
    box.insert("1.0", text)
    box.configure(state="disabled")


def _application_jd(job):
    title = str(job.get("title") or "").strip()
    company = str(job.get("company") or "").strip()
    body = str(job.get("jd") or "")
    header = []
    if title:
        header.append("Job: " + title)
    if company:
        header.append("Company: " + company)
    if not header:
        return body
    return "\n".join(header) + "\n\n" + body


class ApplicationWindow(tk.Toplevel):
    def __init__(
        self,
        owner,
        jid,
        source,
        job=None,
        *,
        model=None,
        rules_path=None,
        output_dir=None,
        initial_draft=None,
        on_exported=None,
        kind=None,
        calls=1,
    ):
        resume_draft._validate_calls(calls)
        self.calls = calls
        self.owner = owner
        self.page = owner.page
        self.jid = jid
        self.kind = normalize_kind(kind)
        self.model = model if model in MODEL_CHOICES else DEFAULT_MODEL
        self.on_exported = on_exported
        live_source = Path(source)
        self.job = job if job is not None else owner.rows[jid]["job"]
        # These values are immutable preview-time snapshots.
        self.jd_body = str(self.job.get("jd") or "")
        self.jd_snapshot = _application_jd(self.job)
        if self.kind == "cover" and hasattr(owner, "cover"):
            self.resume_snapshot = str(owner.cover)
        else:
            self.resume_snapshot = str(owner.resume)
        saved_rules = preferences.get(self._rules_pref_key(), "").strip()
        if rules_path is not None:
            self.rules_path = Path(rules_path).expanduser()
        else:
            self.rules_path = Path(saved_rules).expanduser() if saved_rules else DEFAULT_RULES
        self.rules_text = ""
        self.rules_error = ""
        self.draft = None
        self._review_mode = initial_draft is not None
        self.export_path = None
        self.written_files = []
        self.pdf_dialog = None
        self.busy = False
        self.exporting = False
        self.contact_hits = 0
        self.verification_items = []
        self.new_skills = []
        self.new_numbers = []
        self.new_percentages = []
        self.verify_var = None
        self.verify_check = None
        self.verification_label = None
        self.risk_frame = None
        self.score_label = None
        self.tailored_box = None
        self.cover_box = None
        self._temp = tempfile.TemporaryDirectory(prefix="job-application-")
        self._temp_dir = Path(self._temp.name)
        self.source_snapshot = self._temp_dir / "resume-snapshot.docx"
        try:
            shutil.copyfile(live_source, self.source_snapshot)
            snapshot_text = job_fit.resume_text(self.source_snapshot)
        except OSError:
            self._cleanup_temp()
            if self.kind is None:
                message = "Cannot snapshot the resume. Check whether the file is locked."
            else:
                message = (
                    f"Cannot create {self._source_label()} snapshot. "
                    "Check whether the file is locked."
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
                    f"Reselect {self._source_label()} before generating {self._material_name()}."
                )
            raise ValueError(message) from None
        if snapshot_text != self.resume_snapshot:
            self._cleanup_temp()
            if self.kind is None:
                message = (
                    "Source DOCX changed after matching. Select and match the resume again."
                )
            else:
                message = (
                    "Source DOCX differs from the template. "
                    f"Reselect {self._source_label()} before generating {self._material_name()}."
                )
            raise ValueError(message)
        self.source_path = self.source_snapshot
        self.rules_snapshot_path = self._temp_dir / "rules.md"

        super().__init__(owner)
        self.title(
            f"Generate {self._material_name()} · " + str(self.job.get("title", ""))
        )
        self.geometry(
            f"{min(960, self.winfo_screenwidth() - 80)}x{min(800, self.winfo_screenheight() - 100)}"
        )
        self.transient(owner)
        self.protocol("WM_DELETE_WINDOW", self.close)

        panel = ttk.Frame(self, padding=12)
        panel.pack(fill="both", expand=True)
        self.input_panel = panel

        ttk.Label(
            panel,
            text=f"{self.job.get('title', '')} · {self.job.get('company', '')}",
            wraplength=880,
        ).pack(anchor="w")
        self.instruction = ttk.Label(
            panel,
            text=self._instruction_text(self.model),
            wraplength=880,
        )
        self.instruction.pack(anchor="w", pady=(2, 6))

        model_row = ttk.Frame(panel)
        model_row.pack(anchor="w", pady=(0, 4))
        ttk.Label(model_row, text="Model").pack(side="left")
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

        footer = ttk.Frame(panel)
        footer.pack(side="bottom", fill="x", pady=(6, 0))
        bar = ttk.Frame(footer)
        bar.pack(side="bottom", fill="x", pady=(6, 0))
        self.cancel_button = ttk.Button(bar, text="Cancel", command=self.close)
        self.cancel_button.pack(side="left")
        self.confirm_button = ttk.Button(
            bar, text=f"Confirm generation {self._material_name()}", command=self.confirm
        )
        self.confirm_button.pack(side="right")

        output_row = ttk.Frame(footer)
        output_row.pack(fill="x", pady=(4, 0))
        ttk.Label(output_row, text="Output folder").pack(side="left")
        initial_output = str(output_dir).strip() if output_dir is not None else ""
        saved_output = preferences.get(OUTPUT_PREF, "").strip()
        self.output_var = tk.StringVar(
            value=initial_output or saved_output or str(DEFAULT_OUTPUT_DIR)
        )
        self.output_entry = ttk.Entry(output_row, textvariable=self.output_var)
        self.output_entry.pack(side="left", fill="x", expand=True, padx=(6, 0))
        self.choose_output_button = ttk.Button(
            output_row, text="Choose output folder", command=self.choose_output
        )
        self.choose_output_button.pack(side="left", padx=(6, 0))

        self.warning = ttk.Label(footer, text="", wraplength=880, foreground="#8a3b12")
        self.warning.pack(anchor="w", pady=(6, 2))
        self.cost = ttk.Label(
            footer,
            text=self._cost_text(self.model, 1),
            wraplength=880,
        )
        self.cost.pack(anchor="w", pady=(0, 2))
        self.status = ttk.Label(
            footer,
            text=self._idle_status_text(self.model),
            wraplength=880,
            foreground="#007666",
        )
        self.status.pack(anchor="w", pady=(0, 2))

        tabs = ttk.Notebook(panel)
        tabs.pack(fill="both", expand=True, pady=(4, 0))
        self.preview_tabs = tabs

        jd_tab = ttk.Frame(tabs, padding=(0, 4))
        tabs.add(jd_tab, text="Job description with title and company")
        ttk.Label(jd_tab, text="Description to send, including title and company").pack(anchor="w")
        self.jd_box = self._text_box(jd_tab, self.jd_snapshot, height=8)
        self.jd_box.pack(fill="both", expand=True)

        resume_tab = ttk.Frame(tabs, padding=(0, 4))
        tabs.add(resume_tab, text=f"{self._source_label()} Text")
        ttk.Label(
            resume_tab, text=f"{self._source_label()} Text preview"
        ).pack(anchor="w")
        self.resume_box = self._text_box(resume_tab, self.resume_snapshot, height=8)
        self.resume_box.pack(fill="both", expand=True)

        rules_tab = ttk.Frame(tabs, padding=(0, 4))
        tabs.add(rules_tab, text="Writing rules")
        rules_hint = (
            "Rules (default prompts/application.md, DOCX / MD / TXT)"
            if self.kind is None
            else "Rules (DOCX / MD / TXT)"
        )
        ttk.Label(
            rules_tab,
            text=rules_hint,
        ).pack(anchor="w", pady=(0, 2))
        rules_row = ttk.Frame(rules_tab)
        rules_row.pack(fill="x")
        self.rules_var = tk.StringVar(value=str(self.rules_path))
        self.rules_entry = ttk.Entry(rules_row, textvariable=self.rules_var, state="readonly")
        self.rules_entry.pack(side="left", fill="x", expand=True)
        self.choose_rules_button = ttk.Button(rules_row, text="Change rules", command=self.choose_rules)
        self.choose_rules_button.pack(side="left", padx=(6, 0))
        self.rules_status = ttk.Label(rules_tab, text="", wraplength=880)
        self.rules_status.pack(anchor="w", pady=(2, 1))
        self.rules_box = self._text_box(rules_tab, "", height=5)
        self.rules_box.pack(fill="both", expand=True)

        self._load_rules(self.rules_path, initial=True)
        self._update_contact_warning()
        self.model_var.trace_add("write", lambda *_: self._on_model_change())
        if initial_draft is not None:
            self.draft = initial_draft
            self._show_result(initial_draft)
            self.title(
                f"Review {self._material_name()} · " + str(self.job.get("title", ""))
            )

    def _text_box(self, parent, text, height):
        box = ScrolledText(
            parent, height=height, wrap="word", font=("Segoe UI", 9)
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

    def _word_phrase(self):
        if self.kind is None:
            return "Word"
        return f"{self._material_name()} Word"

    def _cost_text(self, model, job_count=1):
        return model_cost_text(model, job_count, kind=self.kind, calls=self.calls)

    def _instruction_text(self, model):
        label = self._source_label()
        line = f"Current mode: {label}; No network requests until confirmation. Calls per document: {self.calls}. Rules and templates are fixed at preview. No retries."
        if model == "Codex":
            line += " Uses your ChatGPT allowance."
        else:
            line += " Checks your DeepSeek balance first. Charges may apply."
        return line

    def _idle_status_text(self, model):
        if self.kind is None:
            if model == "Codex":
                return "Nothing sent. Confirm to generate using your ChatGPT allowance."
            return "Nothing sent. Confirm to check your balance and generate."
        material = self._material_name()
        if model == "Codex":
            return (
                "Nothing sent. Confirm to use your ChatGPT allowance "
                f"to generate {material}."
            )
        return f"Nothing sent. Confirm to check your balance and generate {material}."

    def _load_rules(self, path, initial=False):
        path = Path(path)
        try:
            text = resume_draft._load_rules(path)
            if not isinstance(text, str) or not text.strip():
                raise ValueError("Empty or invalid rules file.")
        except Exception as exc:
            message = str(exc) if isinstance(exc, ValueError) else "Cannot read the rules file."
            self.rules_error = message
            self.rules_path = path
            self.rules_text = ""
            self.rules_var.set(str(path))
            notice = "Rules unavailable: " + message + " Reselect the rules file before sending."
            self.rules_status.configure(text=notice)
            _set_text(self.rules_box, "(No valid rules loaded)\n" + notice)
            self._update_contact_warning()
            self._refresh_confirm_state()
            return False
        try:
            self._write_rules_snapshot(text)
        except OSError:
            self.rules_error = "Cannot snapshot the rules."
            self.rules_path = path
            self.rules_text = ""
            self.rules_var.set(str(path))
            notice = "Cannot snapshot the rules. Reselect the file before sending."
            self.rules_status.configure(text=notice)
            _set_text(self.rules_box, "(No valid rules loaded)\n" + notice)
            self._update_contact_warning()
            self._refresh_confirm_state()
            return False
        self.rules_path = path
        self.rules_text = text
        self.rules_error = ""
        self.rules_var.set(str(path))
        self.rules_status.configure(text=f"Rules loaded ({len(text)} characters)")
        _set_text(self.rules_box, text)
        self._update_contact_warning()
        self._refresh_confirm_state()
        return True

    def _write_rules_snapshot(self, text):
        self.rules_snapshot_path.write_text(text, encoding="utf-8")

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
        button.configure(state="normal" if valid and not self.busy else "disabled")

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
        if getattr(self, "cost", None) is not None:
            try:
                self.cost.configure(
                    text=self._cost_text(self.model, 1)
                )
            except tk.TclError:
                pass
        instruction = getattr(self, "instruction", None)
        if instruction is not None:
            try:
                instruction.configure(text=self._instruction_text(self.model))
            except tk.TclError:
                pass
        status_label = getattr(self, "status", None)
        if status_label is not None and not self.busy and self.draft is None:
            try:
                status_label.configure(
                    text=self._idle_status_text(self.model)
                )
            except tk.TclError:
                pass
        self._update_contact_warning()

    def _update_contact_warning(self):
        service = (
            "Codex (ChatGPT allowance)"
            if self._selected_model() == "Codex"
            else "DeepSeek Official API"
        )
        hits, text = contact_status(
            self.jd_snapshot,
            self.resume_snapshot,
            self.rules_text,
            service=service,
        )
        self.contact_hits = hits
        self.warning.configure(text=text)

    def choose_rules(self):
        if self.busy:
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
        if self.busy:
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

    def _set_status(self, text, error=False):
        self.status.configure(
            text=text, foreground="#b00020" if error else "#007666"
        )

    def _set_busy_widgets(self, busy):
        state = "disabled" if busy else "normal"
        for button in (
            self.cancel_button,
            self.choose_rules_button,
            self.choose_output_button,
        ):
            button.configure(state=state)
        self.rules_entry.configure(state="disabled" if busy else "readonly")
        self.output_entry.configure(state=state)
        try:
            self.model_combo.configure(state="disabled" if busy else "readonly")
        except tk.TclError:
            pass
        self._refresh_confirm_state()

    def confirm(self):
        if self.busy or self.draft is not None or self._review_mode:
            return
        stale_error = self._validate_live_job()
        if stale_error:
            self._set_status(stale_error, True)
            return
        if not self.resume_snapshot.strip():
            self._set_status(
                f"{self._source_label()} Cannot generate from empty text.", True
            )
            return
        if not self.jd_body.strip():
            self._set_status("A job description is required.", True)
            return
        if self.rules_error or not self.rules_text.strip():
            message = self.rules_error or "Choose a valid rules file first."
            self._set_status(
                "Rules unavailable: " + message + " Reselect the rules file before sending.",
                True,
            )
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
                self._set_status("Enter a key under Models & location and retry.", True)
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
            if not self.rules_snapshot_path.exists():
                self._write_rules_snapshot(self.rules_text)
        except OSError:
            self._set_status("Cannot create preview. Close and retry.", True)
            return

        self.busy = True
        self._set_busy_widgets(True)
        self.protocol("WM_DELETE_WINDOW", lambda: None)
        material = self._material_name()
        if model == "Codex":
            self._set_status(
                f"Generating {material} (per job: {self.calls} model calls using your ChatGPT allowance, "
                "no DeepSeek balance check). Do not resubmit…"
            )
        else:
            self._set_status(
                f"Checking balance and generating {material} (calls: {self.calls} ). Do not resubmit…"
            )
        results = queue.Queue()
        jd = self.jd_snapshot
        resume = self.resume_snapshot
        rules_path = self.rules_snapshot_path
        kind, calls = self.kind, self.calls

        def work():
            try:
                value = generate_with_model(
                    model, key, jd, resume, rules_path, kind=kind, calls=calls
                )
            except core.ApiError as exc:
                results.put(("error", str(exc)))
            except Exception:
                if model == "Codex":
                    results.put(
                        ("error", "Codex Generation interrupted. Check your ChatGPT sign-in and model settings.")
                    )
                else:
                    results.put(("error", "Generation interrupted. Check model settings."))
            else:
                results.put(("ok", value))

        threading.Thread(target=work, daemon=True).start()
        self.after(80, lambda: self._poll(results))

    def _poll(self, results):
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return
        try:
            kind, value = results.get_nowait()
        except queue.Empty:
            if self.busy:
                self.after(80, lambda: self._poll(results))
            return
        if not self.busy:
            return
        self.busy = False
        self.protocol("WM_DELETE_WINDOW", self.close)
        if kind == "ok":
            self.draft = value
            self._show_result(value)
        else:
            self._set_busy_widgets(False)
            self._set_status("Generation failed: " + str(value), True)

    def _rank_score(self, resume):
        fallback = "Skill coverage — · Overall —"
        try:
            rows = job_fit.rank([self.job], resume)
        except Exception:
            return fallback
        if not rows:
            return fallback
        row = rows[0]
        score = "—" if row.get("score") is None else str(row["score"]) + "%"
        total = row.get("total")
        matched = row.get("matched")
        if total:
            count = len(matched) if isinstance(matched, list) else 0
            coverage = f"{score}({count}/{total} items)"
        else:
            coverage = score
        fit = row.get("fit")
        fit_text = "—" if fit is None else str(fit)
        return f"Skill coverage {coverage} · Overall {fit_text}"

    def _show_result(self, draft):
        if self.input_panel is not None:
            self.input_panel.destroy()
            self.input_panel = None
        panel = ttk.Frame(self, padding=16)
        panel.pack(fill="both", expand=True)
        self.result_panel = panel
        ttk.Label(
            panel,
            text=(
                f"{self._material_name()} Generated · "
                f"{self.job.get('title', '')} · {self.job.get('company', '')}"
            ),
            wraplength=880,
        ).pack(anchor="w")
        tailored = draft.get("tailored_resume", "") if isinstance(draft, dict) else ""
        cover = draft.get("cover_letter", "") if isinstance(draft, dict) else ""
        if self.kind != "cover":
            before = self._rank_score(self.resume_snapshot)
            after = self._rank_score(tailored)
            self.score_label = ttk.Label(
                panel,
                text=f"Local match (skills / overall) before: {before}  →  After: {after}",
                wraplength=880,
            )
            self.score_label.pack(anchor="w", pady=(6, 2))
        ttk.Label(
            panel,
            text=(
                f"Review the results, then click Export {self._word_phrase()} to save. "
                "Export will not regenerate documents or call an API."
            ),
            wraplength=880,
        ).pack(anchor="w")

        self.new_skills, self.new_numbers, self.new_percentages = (
            self._new_content_items(draft)
        )
        self.verification_items = (
            [f"Technical skills: {name}" for name in self.new_skills]
            + [f"Numbers: {value}" for value in self.new_numbers]
            + [f"Percentages: {value}" for value in self.new_percentages]
        )
        self.verify_var = tk.BooleanVar(value=False)
        self.verify_var.trace_add("write", lambda *_: self._on_verify_change())

        footer = ttk.Frame(panel)
        footer.pack(side="bottom", fill="x", pady=(8, 0))

        bar = ttk.Frame(footer)
        bar.pack(side="bottom", fill="x", pady=(6, 0))
        self.close_button = ttk.Button(bar, text="Close", command=self.close)
        self.close_button.pack(side="left")
        self.export_button = ttk.Button(
            bar, text=f"Export {self._word_phrase()}", command=self.export_word
        )
        self.export_button.pack(side="right")
        self.convert_pdf_button = ttk.Button(
            bar, text="Convert PDF", command=self.open_pdf_tool, state="disabled"
        )
        self.convert_pdf_button.pack(side="right", padx=(0, 8))

        output_row = ttk.Frame(footer)
        output_row.pack(fill="x", pady=(0, 4))
        ttk.Label(output_row, text="Output folder").pack(side="left")
        self.result_output_entry = ttk.Entry(output_row, textvariable=self.output_var)
        self.result_output_entry.pack(side="left", fill="x", expand=True, padx=(6, 0))
        self.result_choose_output_button = ttk.Button(
            output_row, text="Change output folder", command=self.choose_output
        )
        self.result_choose_output_button.pack(side="left", padx=(6, 0))

        self.export_status = ttk.Label(
            footer,
            text=(
                f"Not exported {self._word_phrase()}.Confirm that you verified the additions before exporting."
                if self.verification_items
                else f"Not exported {self._word_phrase()}.Export saves files locally without resetting or regenerating."
            ),
            wraplength=880,
            foreground="#8a3b12" if self.verification_items else "#007666",
        )
        self.export_status.pack(anchor="w", pady=(0, 2))

        self.risk_frame = ttk.LabelFrame(
            panel,
            text=(
                "Verify additions before exporting"
                if self.verification_items
                else "Manual review"
            ),
        )
        self.risk_frame.pack(fill="x", pady=(6, 2))
        if self.verification_items:
            notice_parts = []
            if self.new_skills:
                notice_parts.append("New technical skills: " + ", ".join(self.new_skills))
            if self.new_numbers:
                notice_parts.append("New numbers: " + ", ".join(self.new_numbers))
            if self.new_percentages:
                notice_parts.append("New percentages: " + ", ".join(self.new_percentages))
            source_missing = (
                "Not in original resume"
                if self.kind is None
                else f"{self._source_label()} Not present in "
            )
            if self.kind == "cover":
                fact_check = "Review all claims before exporting."
            else:
                fact_check = "Scores measure text overlap only. Verify facts separately."
            notice_text = (
                f"Review these additions ({source_missing}, verify each before export):"
                + "; ".join(notice_parts)
                + "."
                + fact_check
            )
            risk_foreground = "#b00020"
        else:
            if self.kind == "cover":
                notice_text = (
                    "No new skills, numbers or percentages found. No checkbox needed. "
                    "Still review all content manually."
                )
            else:
                notice_text = (
                    "No new skills, numbers or percentages found. No checkbox needed. "
                    "Scores do not verify facts. Review everything before export."
                )
            risk_foreground = "#8a3b12"
        current_width = self.winfo_width()
        if current_width <= 1:
            current_width = min(960, self.winfo_screenwidth() - 80)
        wrap = max(220, min(880, current_width - 80))
        self.verification_label = ttk.Label(
            self.risk_frame,
            text=notice_text,
            wraplength=wrap,
            justify="left",
            foreground=risk_foreground,
            font=("Segoe UI", 9, "bold"),
        )
        self.verification_label.pack(fill="x", padx=8, pady=(4, 2))
        self.risk_frame.bind(
            "<Configure>",
            lambda event: self.verification_label.configure(
                wraplength=max(220, event.width - 24)
            ),
        )
        if self.verification_items:
            self.verify_check = ttk.Checkbutton(
                self.risk_frame,
                text="I verified all additions and approve export",
                variable=self.verify_var,
            )
            self.verify_check.pack(anchor="w", padx=8, pady=(2, 6))
        else:
            self.verify_check = None

        self._refresh_export_state()

        panes = ttk.Panedwindow(panel, orient="vertical")
        panes.pack(fill="both", expand=True, pady=(8, 0))
        self.edits_box = self._result_section(
            panes, "Compare edits", self._edits_text(draft), 5
        )
        self.semantic_box = self._result_section(panes, "AI Evidence match", self._semantic_text(draft), 4) if draft.get("items") else None
        if self.kind == "resume":
            self.tailored_box = self._result_section(
                panes, "Full revised resume", str(tailored), 6
            )
        elif self.kind == "cover":
            cover_text = tailored or cover
            self.cover_box = self._result_section(
                panes, "Cover letter", str(cover_text), 6
            )
        else:
            self.cover_box = self._result_section(
                panes, "Cover letter", str(cover), 6
            )

    def _new_content_items(self, draft):
        return new_content_items(draft, self.resume_snapshot)

    def _result_section(self, panes, title, text, height):
        frame = ttk.Frame(panes)
        ttk.Label(frame, text=title).pack(anchor="w")
        box = ScrolledText(
            frame, height=height, wrap="word", font=("Segoe UI", 9)
        )
        box.insert("1.0", text)
        box.configure(state="disabled")
        box.pack(fill="both", expand=True)
        panes.add(frame, weight=1)
        return box

    def _edits_text(self, draft):
        edits = draft.get("edits", []) if isinstance(draft, dict) else []
        skipped = draft.get("skipped_edit_count", 0) if isinstance(draft, dict) else 0
        if not isinstance(skipped, int) or isinstance(skipped, bool) or skipped < 0:
            skipped = 0
        reasons = (
            draft.get("skipped_edit_reasons", "") if isinstance(draft, dict) else ""
        )
        if not isinstance(reasons, str):
            reasons = ""
        notices = []
        if skipped > 0:
            notice = f"Skipped {skipped} invalid edits. Original text retained."
            if reasons.strip():
                notice += f"({reasons.strip()})"
            notices.append(notice + ".")
        if not isinstance(edits, list) or not edits:
            if notices:
                notices.append("No edits applied.")
                return "\n\n".join(notices)
            return "No edits proposed."
        parts = []
        for index, edit in enumerate(edits, 1):
            if not isinstance(edit, dict):
                continue
            parts.append(
                f"{index}. Original: \n{edit.get('original', '')}\n"
                f"Revised: \n{edit.get('replacement', '')}"
            )
        body = "\n\n".join(parts) if parts else "No edits proposed."
        if notices:
            return "\n\n".join(notices) + "\n\n" + body
        return body

    def _semantic_text(self, draft):
        labels = {"direct": "Direct match", "partial": "Partial match", "missing": "No evidence"}
        order = {"missing": 0, "partial": 1, "direct": 2}
        items = draft.get("items", []) if isinstance(draft, dict) else []
        items = [
            item
            for item in (items if isinstance(items, list) else [])
            if isinstance(item, dict)
        ]
        skipped = draft.get("skipped_count", 0) if isinstance(draft, dict) else 0
        parts = []
        if isinstance(skipped, int) and skipped > 0:
            parts.append(
                f"Stage one skipped {skipped} invalid or duplicate entries."
            )
        if not items:
            parts.append("No AI evidence matches.")
            return "\n\n".join(parts)
        ordered = sorted(
            enumerate(items),
            key=lambda pair: (
                order.get(str(pair[1].get("match") or ""), 3),
                pair[0],
            ),
        )
        for _, item in ordered:
            match = str(item.get("match") or "")
            label = labels.get(match, "Check")
            jd_id = str(item.get("jd_id") or "").strip()
            jd_title = f"Job requirement ({jd_id})" if jd_id else "Job requirements"
            resume_ids = item.get("resume_ids")
            ids = (
                [str(rid) for rid in resume_ids if str(rid).strip()]
                if isinstance(resume_ids, list)
                else []
            )
            evidence = (
                "Cover letter evidence" if self.kind == "cover" else "Resume evidence"
            )
            resume_title = (
                f"{evidence}({', '.join(ids)})" if ids else evidence
            )
            resume_text = str(item.get("resume") or "").strip() or "Not found"
            reason = str(item.get("reason") or "").strip() or "No reason provided"
            parts.append(
                f"【{label}】\n"
                f"{jd_title}: {item.get('jd', '')}\n"
                f"AI Reason: {reason}\n"
                f"{resume_title}: {resume_text}"
            )
        return "\n\n".join(parts)

    def _detail(self):
        db = getattr(self.page, "db", None)
        if db is not None and hasattr(db, "detail"):
            return db.detail(self.jid)
        if hasattr(self.page, "detail"):
            return self.page.detail(self.jid)
        raise ValueError("Cannot read the full job record.")

    def _validate_live_job(self):
        page = getattr(self, "page", None)
        db = getattr(page, "db", None)
        detail_fn = getattr(db, "detail", None)
        if not callable(detail_fn):
            detail_fn = getattr(page, "detail", None)
        if not callable(detail_fn):
            return ""
        try:
            current = detail_fn(self.jid)
        except KeyError:
            return "Job unavailable. Close and select again to avoid sending stale data."
        except Exception as exc:
            reason = str(exc) or type(exc).__name__
            return (
                f"Cannot verify current job status: {reason}.Cannot send stale data. Try again later."
            )
        if not isinstance(current, dict):
            return "Invalid job data. Close and select again."
        title = str(self.job.get("title") or self.jid)
        current_jid = current.get("job_id")
        if (
            current_jid not in (None, "")
            and str(current_jid) != str(self.jid)
        ):
            return (
                f"Job {title} ID mismatch. Close and select again."
            )
        if current.get("deleted"):
            return (
                f"Job {title} was deleted. Close and select again."
            )
        stage = current.get("stage")
        if stage not in (None, "") and stage != "Not applied":
            return (
                f"Job {title} is no longer at the Not applied stage. Sending blocked. "
                "Close and select again."
            )
        for field, label in (("title", "Title"), ("company", "Company")):
            if field in current and str(current.get(field) or "") != str(
                self.job.get(field) or ""
            ):
                return (
                    f"Job {title} / {label} changed. Sending blocked. "
                    "Close and select again."
                )
        if "jd" in current and str(current.get("jd") or "") != self.jd_body:
            return (
                f"Job {title} description changed. Sending blocked. "
                "Close and select again."
            )
        current_label = current.get("jd_label")
        if current_label not in (None, "") and current_label != "Confirmed":
            return (
                f"Job {title} description confirmation changed. Sending blocked. "
                "Close and select again."
            )
        return ""

    def _export_blocked(self):
        return bool(self.verification_items) and not bool(
            self.verify_var is not None and self.verify_var.get()
        )

    def _refresh_export_state(self):
        button = getattr(self, "export_button", None)
        if button is None:
            return
        try:
            if not button.winfo_exists():
                return
            blocked = (
                self.exporting
                or self.export_path is not None
                or self._export_blocked()
            )
            button.configure(state="disabled" if blocked else "normal")
        except tk.TclError:
            pass
        pdf_button = getattr(self, "convert_pdf_button", None)
        if pdf_button is None:
            return
        try:
            if not pdf_button.winfo_exists():
                return
            pdf_button.configure(
                state=(
                    "normal"
                    if self.export_path is not None and not self.exporting
                    else "disabled"
                )
            )
        except tk.TclError:
            pass

    def _on_verify_change(self):
        if getattr(self, "export_status", None) is not None:
            try:
                if self.export_path is None and self.verification_items:
                    if self.verify_var.get():
                        self.export_status.configure(
                            text=(
                                f"Additions verified. Ready to export {self._word_phrase()}."
                                "Export will not regenerate documents."
                            ),
                            foreground="#007666",
                        )
                    else:
                        self.export_status.configure(
                            text=(
                                f"Not exported {self._word_phrase()}."
                                "Confirm that you verified the additions before exporting."
                            ),
                            foreground="#8a3b12",
                        )
            except tk.TclError:
                pass
        self._refresh_export_state()

    def export_word(self):
        if self.exporting or self.draft is None or self.export_path is not None:
            return
        if self._export_blocked():
            self.export_status.configure(
                text="Export blocked. Verify new claims first.",
                foreground="#b00020",
            )
            self._refresh_export_state()
            return
        out_text = self.output_var.get().strip()
        if not out_text:
            self.export_status.configure(
                text="Choose an output folder and retry. No regeneration needed.",
                foreground="#b00020",
            )
            return
        self.exporting = True
        self.export_button.configure(state="disabled")
        self.export_status.configure(
            text=f"Exporting {self._word_phrase()}…", foreground="#007666"
        )
        try:
            output_dir = Path(out_text).expanduser()
            if output_dir.exists() and not output_dir.is_dir():
                raise ValueError("Output path is not a directory.")
            output_dir.mkdir(parents=True, exist_ok=True)
            detail = self._detail()
            module = application_export
            if module is None:
                module = importlib.import_module("application_export")
            written_files = [] if self.kind is not None else None
            if written_files is not None:
                result = module.export_application(
                    Path(self.source_path),
                    detail,
                    self.draft,
                    output_dir,
                    written_files=written_files,
                )
            else:
                result = module.export_application(
                    Path(self.source_path), detail, self.draft, output_dir
                )
            result = result if isinstance(result, Path) else Path(result)
            self.export_path = result
            if written_files is not None:
                self.written_files = [Path(path) for path in written_files]
            preferences.set_value(OUTPUT_PREF, str(output_dir))
            callback = getattr(self, "on_exported", None)
            if callable(callback):
                try:
                    callback(self, result)
                except Exception:
                    pass
            lines = [f"Exported: {output_dir}"]
            lines.extend(str(path) for path in self.written_files)
            success_text = "\n".join(lines)
            self.export_status.configure(
                text=success_text,
                foreground="#007666",
            )
        except Exception as exc:
            message = str(exc) or type(exc).__name__
            self.export_status.configure(
                text=f"Export failed: {message}.Fix the issue and retry without regenerating.",
                foreground="#b00020",
            )
        finally:
            self.exporting = False
            self._refresh_export_state()

    def _pdf_source_files(self):
        if self.export_path is None:
            return []
        if self.written_files:
            docs = [
                path
                for path in self.written_files
                if path.suffix.lower() == ".docx"
            ]
            if docs:
                return docs
        base = Path(self.export_path)
        if base.is_dir():
            if self.kind == "resume":
                return [base / "username_resume.docx"]
            if self.kind == "cover":
                return [base / "username_coverletter.docx"]
            return [
                base / "username_resume.docx",
                base / "username_coverletter.docx",
            ]
        if base.is_file() and base.suffix.lower() == ".docx":
            return [base]
        return []

    def open_pdf_tool(self):
        if self.export_path is None:
            return
        dialog = getattr(self, "pdf_dialog", None)
        if dialog is not None:
            try:
                if dialog.winfo_exists():
                    dialog.lift()
                    dialog.focus_set()
                    return
            except tk.TclError:
                pass
            self.pdf_dialog = None
        files = self._pdf_source_files()
        if not files:
            self.export_status.configure(
                text="No exported Word file found. Cannot open the PDF tool.",
                foreground="#b00020",
            )
            return
        self.pdf_dialog = PdfConvertDialog(
            self, files=files, on_close=self._on_pdf_dialog_closed
        )

    def _on_pdf_dialog_closed(self):
        self.pdf_dialog = None

    def _pdf_dialog_busy(self):
        dialog = getattr(self, "pdf_dialog", None)
        if dialog is None:
            return False
        try:
            if not dialog.winfo_exists():
                return False
        except (tk.TclError, AttributeError):
            return False
        checker = getattr(dialog, "is_busy", None)
        if callable(checker):
            try:
                return bool(checker())
            except tk.TclError:
                return False
        panel = getattr(dialog, "panel", None)
        worker = getattr(panel, "has_active_work", None)
        if callable(worker):
            try:
                return bool(worker())
            except tk.TclError:
                return False
        return bool(getattr(panel, "_running", False))

    def _raise_pdf_dialog(self):
        dialog = getattr(self, "pdf_dialog", None)
        if dialog is None:
            return
        try:
            dialog.deiconify()
            dialog.lift()
            dialog.focus_set()
        except tk.TclError:
            return

    def has_active_work(self):
        return bool(self.busy or self.exporting or self._pdf_dialog_busy())

    def close(self):
        if self.busy or self.exporting:
            return
        if self._pdf_dialog_busy():
            self._raise_pdf_dialog()
            return
        if (
            not self._review_mode
            and self.draft is not None
            and self.export_path is None
        ):
            if not messagebox.askyesno(
                "Close preview",
                "This draft has not been exported. Closing will discard it permanently. Continue?",
                parent=self,
            ):
                return
        try:
            self.destroy()
        except tk.TclError:
            return

    def destroy(self):
        if self.busy or self.exporting or self._pdf_dialog_busy():
            return
        dialog = getattr(self, "pdf_dialog", None)
        if dialog is not None:
            try:
                if dialog.winfo_exists():
                    dialog.close()
            except tk.TclError:
                pass
            self.pdf_dialog = None
        self._cleanup_temp()
        super().destroy()

    def _cleanup_temp(self):
        temp = getattr(self, "_temp", None)
        if temp is not None:
            try:
                temp.cleanup()
            except OSError:
                pass
            self._temp = None
