"""Shared local PDF tool for tabs and dialogs."""
from pathlib import Path
import base64
import importlib
import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import ttk, filedialog

import preferences

pdf_export = None
INPUT_PREF = "pdf_input_dir"
OUTPUT_PREF = "pdf_output_dir"


def _backend():
    module = globals().get("pdf_export")
    if module is None:
        try:
            module = importlib.import_module("pdf_export")
        except Exception as exc:
            message = str(exc) or type(exc).__name__
            raise RuntimeError("PDF Conversion unavailable: " + message) from exc
        globals()["pdf_export"] = module
    return module


def _error_text(exc):
    return str(exc) or type(exc).__name__


def _normalize_result(info, source, output_dir=None):
    if not isinstance(info, dict):
        raise ValueError("Invalid converter response.")
    raw_path = info.get("path")
    if not isinstance(raw_path, (str, os.PathLike)):
        raise ValueError("Converter returned no PDF path.")
    pdf_path = Path(raw_path).expanduser()
    if not pdf_path.is_absolute():
        if output_dir is not None:
            base = Path(output_dir).expanduser()
        else:
            base = Path(source).expanduser().parent
        pdf_path = base / pdf_path
    pdf_path = pdf_path.resolve()
    try:
        pages = int(info.get("pages"))
    except (TypeError, ValueError):
        raise ValueError("PDF Invalid page count.") from None
    if pages < 1:
        raise ValueError("PDF Invalid page count.")
    try:
        words = int(info.get("words", 0) or 0)
    except (TypeError, ValueError):
        raise ValueError("PDF Invalid word count.") from None
    if words < 0:
        words = 0
    raw_warnings = info.get("warnings", [])
    if raw_warnings is None:
        raw_warnings = []
    elif isinstance(raw_warnings, str):
        raw_warnings = [raw_warnings]
    elif not isinstance(raw_warnings, (list, tuple)):
        raw_warnings = [raw_warnings]
    warnings = [str(item) for item in raw_warnings if str(item).strip()]
    return {"path": pdf_path, "pages": pages, "words": words, "warnings": warnings}


def _open_with_system(path):
    target = str(path)
    if hasattr(os, "startfile"):
        os.startfile(target)
    elif sys.platform == "darwin":
        subprocess.Popen(["open", target])
    else:
        subprocess.Popen(["xdg-open", target])


class PdfConvertPanel(ttk.Frame):
    def __init__(self, parent, files=None, output_dir=None):
        super().__init__(parent, padding=10)
        self.rows = {}
        self._order = []
        self._index = {}
        self._next_iid = 1
        self._selected_iid = None
        self._running = False
        self._closed = False
        self._batch_id = 0
        self._batch_total = 0
        self._batch_finished = 0
        self._batch_success = 0
        self._job_queue = queue.Queue()
        self._job_after = None
        self._preview_queue = queue.Queue()
        self._preview_after = None
        self._preview_token = 0
        self._preview_waiting = False
        self._preview_iid = None
        self._preview_page = 0
        self._preview_message = "Select a converted file to preview PDF"
        self._preview_error = False
        self._photo = None
        self._last_preview_bytes = None
        self._batch_output_text = ""
        self._build()
        saved_output = preferences.get(OUTPUT_PREF, "").strip()
        if saved_output:
            self.output_var.set(saved_output)
        if output_dir is not None:
            self.output_var.set(str(output_dir))
        if files:
            self.add_files(files)
        self._refresh_actions()

    # ---------- 界面 ----------
    def _build(self):
        toolbar = ttk.Frame(self)
        toolbar.pack(fill="x")
        self.choose_button = ttk.Button(
            toolbar, text="Choose DOCX", command=self.choose_files
        )
        self.choose_button.pack(side="left")
        self.remove_button = ttk.Button(
            toolbar, text="Remove selected", command=self.remove_selected
        )
        self.remove_button.pack(side="left", padx=(6, 0))
        self.clear_button = ttk.Button(
            toolbar, text="Clear list", command=self.clear_files
        )
        self.clear_button.pack(side="left", padx=(6, 0))
        ttk.Label(toolbar, text="Select multiple files to convert sequentially").pack(side="left", padx=(10, 0))

        output_row = ttk.Frame(self)
        output_row.pack(fill="x", pady=(6, 0))
        ttk.Label(output_row, text="Output folder (blank = same as source)").pack(side="left")
        self.output_var = tk.StringVar(value="")
        self.output_entry = ttk.Entry(output_row, textvariable=self.output_var)
        self.output_entry.pack(side="left", fill="x", expand=True, padx=(6, 0))
        self.choose_output_button = ttk.Button(
            output_row, text="Choose folder", command=self.choose_output_dir
        )
        self.choose_output_button.pack(side="left", padx=(6, 0))
        self.source_dir_button = ttk.Button(
            output_row, text="Use source folder", command=self.use_source_dir
        )
        self.source_dir_button.pack(side="left", padx=(6, 0))

        self.hint_label = ttk.Label(
            self,
            text=(
                "Save Word edits before clicking Start conversion. "
                "Files run in order. One failure will not stop others. Use Reconvert selected after editing."
            ),
            wraplength=820,
        )
        self.hint_label.pack(anchor="w", pady=(6, 0))
        self.bind("<Configure>", self._resize_hint, add="+")

        main = ttk.Frame(self)
        main.pack(fill="both", expand=True, pady=(8, 0))
        main.columnconfigure(0, weight=3, minsize=320)
        main.columnconfigure(1, weight=2, minsize=240)
        main.rowconfigure(0, weight=1)

        left = ttk.Frame(main)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        left.columnconfigure(0, weight=1)
        left.rowconfigure(0, weight=1)
        self._left = left

        tree_box = ttk.Frame(left)
        tree_box.grid(row=0, column=0, sticky="nsew")
        tree_box.columnconfigure(0, weight=1)
        tree_box.rowconfigure(0, weight=1)
        columns = ("name", "status", "pages", "words", "warnings")
        self.tree = ttk.Treeview(
            tree_box,
            columns=columns,
            show="headings",
            selectmode="browse",
            height=6,
        )
        self.tree.heading("name", text="File")
        self.tree.heading("status", text="Status")
        self.tree.heading("pages", text="Pages")
        self.tree.heading("words", text="Words")
        self.tree.heading("warnings", text="Warning")
        self.tree.column("name", width=140, minwidth=100, stretch=True)
        self.tree.column("status", width=64, minwidth=56, stretch=False)
        self.tree.column("pages", width=44, minwidth=38, stretch=False)
        self.tree.column("words", width=48, minwidth=40, stretch=False)
        self.tree.column("warnings", width=120, minwidth=80, stretch=True)
        self.tree.grid(row=0, column=0, sticky="nsew")
        ybar = ttk.Scrollbar(tree_box, orient="vertical", command=self.tree.yview)
        ybar.grid(row=0, column=1, sticky="ns")
        xbar = ttk.Scrollbar(tree_box, orient="horizontal", command=self.tree.xview)
        xbar.grid(row=1, column=0, sticky="ew")
        self.tree.configure(yscrollcommand=ybar.set, xscrollcommand=xbar.set)
        self.tree.bind("<<TreeviewSelect>>", self._on_tree_select)

        self.detail_label = ttk.Label(
            left,
            text="Select a file for its full path, warnings and output location.",
            wraplength=420,
            justify="left",
            foreground="#4b5d6b",
        )
        self.detail_label.grid(row=1, column=0, sticky="ew", pady=(4, 2))

        actions = ttk.Frame(left)
        actions.grid(row=2, column=0, sticky="ew", pady=(2, 0))
        self.start_button = ttk.Button(actions, text="Start conversion", command=self.start)
        self.start_button.pack(side="left")
        self.reconvert_button = ttk.Button(
            actions, text="Reconvert selected", command=self.reconvert_selected
        )
        self.reconvert_button.pack(side="left", padx=(6, 0))
        self.retry_button = ttk.Button(
            actions, text="Retry failed", command=self.retry_failed
        )
        self.retry_button.pack(side="left", padx=(6, 0))

        self.status_label = ttk.Label(
            left,
            text="Choose a local DOCX file.",
            wraplength=420,
            justify="left",
            foreground="#23506b",
        )
        self.status_label.grid(row=3, column=0, sticky="ew", pady=(4, 0))
        left.bind("<Configure>", self._resize_detail, add="+")

        right = ttk.Frame(main)
        right.grid(row=0, column=1, sticky="nsew")
        right.columnconfigure(0, weight=1)
        right.rowconfigure(2, weight=1)

        nav = ttk.Frame(right)
        nav.grid(row=0, column=0, sticky="ew")
        self.prev_button = ttk.Button(nav, text="Previous", command=self.prev_page)
        self.prev_button.pack(side="left")
        self.page_label = ttk.Label(nav, text="— / —", anchor="center")
        self.page_label.pack(side="left", expand=True)
        self.next_button = ttk.Button(nav, text="Next", command=self.next_page)
        self.next_button.pack(side="right")

        open_row = ttk.Frame(right)
        open_row.grid(row=1, column=0, sticky="ew", pady=(4, 4))
        self.open_pdf_button = ttk.Button(
            open_row, text="Open PDF", command=self.open_pdf
        )
        self.open_pdf_button.pack(side="left")
        self.open_folder_button = ttk.Button(
            open_row, text="Open folder", command=self.open_folder
        )
        self.open_folder_button.pack(side="left", padx=(6, 0))

        canvas_box = ttk.Frame(right)
        canvas_box.grid(row=2, column=0, sticky="nsew")
        canvas_box.columnconfigure(0, weight=1)
        canvas_box.rowconfigure(0, weight=1)
        self.preview_canvas = tk.Canvas(
            canvas_box,
            width=240,
            height=180,
            bg="#eef2f5",
            highlightthickness=1,
            highlightbackground="#c5d0d8",
        )
        self.preview_canvas.grid(row=0, column=0, sticky="nsew")
        self.preview_y = ttk.Scrollbar(
            canvas_box, orient="vertical", command=self.preview_canvas.yview
        )
        self.preview_y.grid(row=0, column=1, sticky="ns")
        self.preview_x = ttk.Scrollbar(
            canvas_box, orient="horizontal", command=self.preview_canvas.xview
        )
        self.preview_x.grid(row=1, column=0, sticky="ew")
        self.preview_canvas.configure(
            yscrollcommand=self.preview_y.set,
            xscrollcommand=self.preview_x.set,
        )
        self.preview_canvas.bind("<Configure>", self._on_canvas_configure)
        self.preview_canvas.bind("<MouseWheel>", self._on_mousewheel)
        self._draw_preview_message()

    def _resize_hint(self, event):
        try:
            self.hint_label.configure(wraplength=max(260, event.width - 24))
        except tk.TclError:
            pass

    def _resize_detail(self, event):
        try:
            self.detail_label.configure(wraplength=max(150, event.width - 12))
            self.status_label.configure(wraplength=max(150, event.width - 12))
        except tk.TclError:
            pass

    def _on_canvas_configure(self, event):
        if self._photo is None:
            self._draw_preview_message()

    def _on_mousewheel(self, event):
        try:
            delta = -1 if event.delta > 0 else 1
            self.preview_canvas.yview_scroll(delta, "units")
        except tk.TclError:
            pass
        return "break"

    # ---------- 文件列表 ----------
    def _row_values(self, row):
        name = row["source"].name
        status = row["status"]
        if status == "Succeeded":
            pages = row["pages"] if row["pages"] is not None else "—"
            words = row["words"] if row["words"] is not None else "—"
            warnings_text = "; ".join(row["warnings"]) if row["warnings"] else "—"
        elif status == "Failed":
            pages = "—"
            words = "—"
            warnings_text = row["error"] or "Conversion failed"
        else:
            pages = "—"
            words = "—"
            warnings_text = "—"
        return (name, status, pages, words, warnings_text)

    def _refresh_row(self, iid):
        row = self.rows.get(iid)
        if row is None:
            return
        try:
            if self.tree.exists(iid):
                self.tree.item(iid, values=self._row_values(row))
        except tk.TclError:
            pass

    def choose_files(self):
        if self._running or self._closed:
            return
        self.add_files(None)

    def add_files(self, paths=None):
        if self._running or self._closed:
            return
        if paths is None:
            options = dict(
                parent=self,
                title="Select Word documents",
                filetypes=[("Word Document", "*.docx"), ("All files", "*.*")],
            )
            saved_input = preferences.initial_dir(INPUT_PREF)
            if not saved_input:
                for iid in self._order:
                    parent = self.rows[iid]["source"].parent
                    if parent.is_dir():
                        saved_input = str(parent)
                        break
            if saved_input:
                options["initialdir"] = saved_input
            chosen = filedialog.askopenfilenames(**options)
            if not chosen:
                return
            self._remember_input_dir(chosen)
            paths = chosen
        elif isinstance(paths, (str, os.PathLike)):
            paths = [paths]
        added = 0
        skipped = 0
        for item in paths:
            if not item:
                continue
            try:
                source = Path(item).expanduser().resolve()
            except (OSError, RuntimeError, ValueError):
                skipped += 1
                continue
            if source.suffix.lower() != ".docx":
                skipped += 1
                continue
            key = str(source).casefold()
            if key in self._index:
                continue
            iid = f"row-{self._next_iid}"
            self._next_iid += 1
            self.rows[iid] = {
                "source": source,
                "status": "Pending",
                "pages": None,
                "words": None,
                "warnings": [],
                "pdf_path": None,
                "error": "",
                "version": 0,
            }
            self._order.append(iid)
            self._index[key] = iid
            try:
                self.tree.insert("", "end", iid=iid, values=self._row_values(self.rows[iid]))
            except tk.TclError:
                pass
            added += 1
        if added:
            message = f"Added {added} DOCX files."
            if skipped:
                message += f"Ignored {skipped} non-DOCX files."
            self._set_status(message)
        elif skipped:
            self._set_status(f"Ignored {skipped} non-DOCX files.", error=True)
        self._refresh_actions()

    def _remember_input_dir(self, paths):
        for item in paths:
            if not item:
                continue
            try:
                path = Path(item).expanduser()
                if not path.is_absolute():
                    path = path.resolve()
                directory = path if path.is_dir() else path.parent
                if str(directory):
                    preferences.set_value(INPUT_PREF, str(directory))
                    return
            except (OSError, RuntimeError, ValueError):
                continue

    def choose_output_dir(self):
        if self._running or self._closed:
            return
        current = self.output_var.get().strip()
        initial = None
        if current:
            try:
                candidate = Path(current).expanduser()
                if candidate.is_dir():
                    initial = str(candidate)
            except (OSError, RuntimeError, ValueError):
                initial = None
        if initial is None:
            saved = preferences.initial_dir(OUTPUT_PREF)
            if saved:
                initial = saved
        if initial is None:
            for iid in self._order:
                parent = self.rows[iid]["source"].parent
                if parent.is_dir():
                    initial = str(parent)
                    break
        if initial is None:
            initial = str(Path.home())
        path = filedialog.askdirectory(
            parent=self, title="Choose PDF output folder", initialdir=initial
        )
        if path:
            self.output_var.set(path)
            preferences.set_value(OUTPUT_PREF, str(Path(path).expanduser()))

    def use_source_dir(self):
        if self._running or self._closed:
            return
        self.output_var.set("")
        preferences.set_value(OUTPUT_PREF, "")
        self._set_status("Output beside each source DOCX.")

    def remove_selected(self):
        if self._running or self._closed:
            return
        selection = list(self.tree.selection())
        if not selection:
            return
        for iid in selection:
            row = self.rows.pop(iid, None)
            if row is None:
                continue
            key = str(row["source"]).casefold()
            if self._index.get(key) == iid:
                self._index.pop(key, None)
            if iid in self._order:
                self._order.remove(iid)
            try:
                self.tree.delete(iid)
            except tk.TclError:
                pass
        if self._selected_iid in selection or self._selected_iid not in self.rows:
            self._selected_iid = None
            self._invalidate_preview("Select a converted file to preview PDF")
            self._update_detail()
        self._set_status("Removed from list only. Files unchanged.")
        self._refresh_actions()

    def clear_files(self):
        if self._running or self._closed:
            return
        self.rows.clear()
        self._order.clear()
        self._index.clear()
        self._selected_iid = None
        try:
            children = self.tree.get_children()
            if children:
                self.tree.delete(*children)
        except tk.TclError:
            pass
        self._invalidate_preview("Select a converted file to preview PDF")
        self._update_detail()
        self._set_status("List cleared. Files unchanged.")
        self._refresh_actions()

    def _set_status(self, text, error=False):
        try:
            self.status_label.configure(
                text=text, foreground="#b00020" if error else "#23506b"
            )
        except tk.TclError:
            pass

    def has_active_work(self):
        return bool(self._running or self._preview_waiting)

    def _selected_row(self):
        if self._selected_iid is None:
            return None
        return self.rows.get(self._selected_iid)

    def _update_detail(self):
        row = self._selected_row()
        if row is None:
            try:
                self.detail_label.configure(
                    text="Select a file for its full path, warnings and output location."
                )
            except tk.TclError:
                pass
            return
        parts = ["Source: " + str(row["source"])]
        if row["status"] == "Succeeded":
            if row.get("pdf_path") is not None:
                parts.append("PDF: " + str(row["pdf_path"]))
            if row.get("warnings"):
                parts.append("Warning: " + "; ".join(row["warnings"]))
            else:
                parts.append("No warnings")
        elif row["status"] == "Failed":
            parts.append("Failure: " + (row.get("error") or "Unknown error"))
        else:
            parts.append("Status: " + row["status"])
        try:
            self.detail_label.configure(text="\n".join(parts))
        except tk.TclError:
            pass

    def _refresh_actions(self):
        if self._closed:
            return
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return

        def set_state(button, enabled):
            try:
                button.configure(state="normal" if enabled else "disabled")
            except tk.TclError:
                pass

        running = self._running
        rows = list(self.rows.values())
        has_pending = any(
            row["status"] in ("Pending", "Failed") for row in rows
        )
        has_failed = any(row["status"] == "Failed" for row in rows)
        selected = self._selected_row()
        selected_ok = bool(
            selected
            and selected["status"] == "Succeeded"
            and selected.get("pdf_path") is not None
        )
        try:
            has_selection = bool(self.tree.selection())
        except tk.TclError:
            has_selection = False
        set_state(self.choose_button, not running)
        set_state(self.remove_button, not running and has_selection)
        set_state(self.clear_button, not running and bool(rows))
        set_state(self.choose_output_button, not running)
        set_state(self.source_dir_button, not running)
        set_state(self.start_button, not running and has_pending)
        set_state(self.reconvert_button, not running and selected is not None)
        set_state(self.retry_button, not running and has_failed)
        set_state(self.open_pdf_button, selected_ok)
        set_state(self.open_folder_button, selected_ok)
        try:
            self.output_entry.configure(state="disabled" if running else "normal")
        except tk.TclError:
            pass
        self._update_nav_buttons()

    # ---------- 选中与预览 ----------
    def select_row(self, iid):
        if iid not in self.rows:
            return
        try:
            self.tree.selection_set(iid)
            self.tree.focus(iid)
            self.tree.see(iid)
        except tk.TclError:
            pass
        self._on_tree_select()

    def _on_tree_select(self, event=None):
        try:
            selection = self.tree.selection()
        except tk.TclError:
            selection = ()
        iid = selection[0] if selection else None
        self._selected_iid = iid
        self._update_detail()
        self._update_preview_for_selection()
        self._refresh_actions()

    def _update_preview_for_selection(self):
        row = self._selected_row()
        if row is None:
            self._invalidate_preview("Select a converted file to preview PDF")
            return
        if row["status"] == "Succeeded" and row.get("pdf_path") is not None:
            self._request_preview(self._selected_iid, 1)
            return
        if row["status"] == "Failed":
            message = "Conversion failed. No preview."
        elif row["status"] in ("Waiting", "Converting"):
            message = "Converting. Preview will open automatically."
        else:
            message = "Click Start conversion."
        self._invalidate_preview(message)

    def _invalidate_preview(self, message="Select a converted file to preview PDF", error=False):
        self._preview_token += 1
        self._preview_waiting = False
        self._preview_iid = None
        self._preview_page = 0
        self._set_preview_message(message, error=error)
        try:
            self.page_label.configure(text="— / —")
        except tk.TclError:
            pass
        self._update_nav_buttons()

    def _set_preview_message(self, text, error=False):
        self._preview_message = str(text)
        self._preview_error = bool(error)
        self._last_preview_bytes = None
        self._draw_preview_message()

    def _draw_preview_message(self):
        try:
            canvas = self.preview_canvas
            canvas.delete("all")
            self._photo = None
            width = max(canvas.winfo_width(), 160)
            height = max(canvas.winfo_height(), 120)
            canvas.create_text(
                width // 2,
                height // 2,
                text=self._preview_message,
                width=max(120, width - 24),
                fill="#b00020" if self._preview_error else "#526679",
                justify="center",
                tags="message",
            )
            canvas.configure(scrollregion=(0, 0, width, height))
        except tk.TclError:
            pass

    def _show_preview_image(self, data):
        try:
            photo = tk.PhotoImage(
                data=base64.b64encode(bytes(data)).decode("ascii")
            )
        except Exception as exc:
            self._set_preview_message("Preview failed: " + _error_text(exc), error=True)
            return False
        self._photo = photo
        self._preview_message = ""
        self._preview_error = False
        try:
            canvas = self.preview_canvas
            canvas.delete("all")
            width = photo.width()
            height = photo.height()
            pad = 8
            canvas.create_image(pad, pad, anchor="nw", image=photo, tags="page")
            view_w = max(canvas.winfo_width(), 1)
            view_h = max(canvas.winfo_height(), 1)
            canvas.configure(
                scrollregion=(
                    0,
                    0,
                    max(width + pad * 2, view_w),
                    max(height + pad * 2, view_h),
                )
            )
            canvas.xview_moveto(0)
            canvas.yview_moveto(0)
        except tk.TclError:
            pass
        return True

    def _request_preview(self, iid, page):
        row = self.rows.get(iid)
        if row is None or row["status"] != "Succeeded" or row.get("pdf_path") is None:
            return
        pages = int(row.get("pages") or 1)
        page = max(1, min(int(page), pages))
        self._preview_token += 1
        token = self._preview_token
        self._preview_waiting = True
        self._preview_iid = iid
        self._preview_page = page
        pdf_path = Path(row["pdf_path"])
        try:
            self.page_label.configure(text=f"Page {page} of {pages}")
        except tk.TclError:
            pass
        self._set_preview_message(f"Previewing page {page} / {pages} …")
        self._update_nav_buttons()
        results = self._preview_queue

        def work():
            try:
                backend = _backend()
                data = backend.render_page(pdf_path, page)
                if not isinstance(data, (bytes, bytearray)):
                    raise TypeError("Renderer returned no PNG data.")
                results.put(("ok", token, page, bytes(data)))
            except Exception as exc:
                results.put(("error", token, page, _error_text(exc)))

        threading.Thread(target=work, daemon=True).start()
        self._schedule_preview_poll()

    def _schedule_preview_poll(self):
        if self._closed:
            return
        if self._preview_after is None:
            try:
                self._preview_after = self.after(50, self._poll_preview)
            except tk.TclError:
                self._preview_after = None

    def _poll_preview(self):
        self._preview_after = None
        if self._closed:
            return
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return
        while True:
            try:
                kind, token, page, payload = self._preview_queue.get_nowait()
            except queue.Empty:
                break
            if token != self._preview_token:
                continue
            self._preview_waiting = False
            if kind == "ok":
                row = self.rows.get(self._preview_iid)
                if (
                    row is None
                    or row["status"] != "Succeeded"
                    or row.get("pdf_path") is None
                ):
                    continue
                if self._show_preview_image(payload):
                    self._last_preview_bytes = payload
            else:
                self._set_preview_message("Preview failed: " + str(payload), error=True)
            self._update_nav_buttons()
        if self._preview_waiting:
            self._schedule_preview_poll()

    def _update_nav_buttons(self):
        if self._closed:
            return
        row = self._selected_row()
        enabled = bool(
            row
            and row["status"] == "Succeeded"
            and row.get("pdf_path") is not None
        )
        prev_state = "disabled"
        next_state = "disabled"
        if enabled:
            pages = max(1, int(row.get("pages") or 1))
            page = self._preview_page or 1
            prev_state = "normal" if page > 1 else "disabled"
            next_state = "normal" if page < pages else "disabled"
        try:
            self.prev_button.configure(state=prev_state)
            self.next_button.configure(state=next_state)
        except tk.TclError:
            pass

    def prev_page(self):
        row = self._selected_row()
        if row is None or row["status"] != "Succeeded" or row.get("pdf_path") is None:
            return
        page = self._preview_page or 1
        if page <= 1:
            return
        self._request_preview(self._selected_iid, page - 1)

    def next_page(self):
        row = self._selected_row()
        if row is None or row["status"] != "Succeeded" or row.get("pdf_path") is None:
            return
        pages = max(1, int(row.get("pages") or 1))
        page = self._preview_page or 1
        if page >= pages:
            return
        self._request_preview(self._selected_iid, page + 1)

    def open_pdf(self):
        self._open_selected_path(folder=False)

    def open_folder(self):
        self._open_selected_path(folder=True)

    def _open_selected_path(self, folder=False):
        row = self._selected_row()
        if row is None or row["status"] != "Succeeded" or row.get("pdf_path") is None:
            return
        pdf_path = Path(row["pdf_path"])
        target = pdf_path.parent if folder else pdf_path
        try:
            _open_with_system(target)
        except Exception as exc:
            self._set_status("Cannot open: " + _error_text(exc), error=True)

    # ---------- 转换 ----------
    def _current_output_dir(self):
        text = self.output_var.get().strip()
        if not text:
            return None
        try:
            return Path(text).expanduser().resolve()
        except (OSError, RuntimeError, ValueError):
            return Path(text).expanduser()

    def start(self):
        if self._running or self._closed:
            return
        if not self._order:
            self._set_status("Choose a DOCX first.", error=True)
            return
        iids = [
            iid
            for iid in self._order
            if self.rows[iid]["status"] in ("Pending", "Failed")
        ]
        if not iids:
            self._set_status(
                "Nothing pending. Save Word edits and use Reconvert selected."
            )
            return
        self._start_jobs(iids)

    def reconvert_selected(self):
        if self._running or self._closed:
            return
        iid = self._selected_iid
        if not iid or iid not in self.rows:
            self._set_status("Select files to reconvert.", error=True)
            return
        self._start_jobs([iid])

    def retry_failed(self):
        if self._running or self._closed:
            return
        iids = [
            iid for iid in self._order if self.rows[iid]["status"] == "Failed"
        ]
        if not iids:
            self._set_status("No failures to retry.")
            return
        self._start_jobs(iids)

    def _start_jobs(self, iids):
        if self._running or self._closed:
            return
        iids = [iid for iid in iids if iid in self.rows]
        if not iids:
            return
        while True:
            try:
                self._job_queue.get_nowait()
            except queue.Empty:
                break
        self._batch_id += 1
        batch_id = self._batch_id
        self._batch_total = len(iids)
        self._batch_finished = 0
        self._batch_success = 0
        self._running = True
        selected_affected = self._selected_iid in iids
        if selected_affected and self._selected_iid is not None:
            self._invalidate_preview("Reconverting. Preview will open automatically…")
        jobs = []
        for iid in iids:
            row = self.rows[iid]
            row["status"] = "Waiting"
            row["pages"] = None
            row["words"] = None
            row["warnings"] = []
            row["pdf_path"] = None
            row["error"] = ""
            row["version"] = row.get("version", 0) + 1
            self._refresh_row(iid)
            jobs.append((iid, row["source"]))
        if selected_affected:
            self._update_detail()
        output_dir = self._current_output_dir()
        self._batch_output_text = self.output_var.get().strip()
        self._set_status(f"Converting in sequence: 0/{len(jobs)}…")
        self._refresh_actions()
        results = self._job_queue

        def worker():
            backend = None
            backend_error = ""
            try:
                backend = _backend()
            except Exception as exc:
                backend_error = _error_text(exc)
            for iid, source in jobs:
                results.put(("start", batch_id, iid))
                if backend is None:
                    results.put(("error", batch_id, iid, backend_error))
                    continue
                try:
                    info = backend.convert_docx(Path(source), output_dir)
                    converted = _normalize_result(info, source, output_dir)
                except Exception as exc:
                    results.put(("error", batch_id, iid, _error_text(exc)))
                else:
                    results.put(("ok", batch_id, iid, converted))
            results.put(("done", batch_id))

        threading.Thread(target=worker, daemon=True).start()
        try:
            self._job_after = self.after(60, self._poll_jobs)
        except tk.TclError:
            self._job_after = None

    def _poll_jobs(self):
        self._job_after = None
        if self._closed:
            return
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return
        while True:
            try:
                event = self._job_queue.get_nowait()
            except queue.Empty:
                break
            kind = event[0]
            if kind == "start":
                _, batch_id, iid = event
                if batch_id != self._batch_id or not self._running:
                    continue
                row = self.rows.get(iid)
                if row is None:
                    continue
                row["status"] = "Converting"
                self._refresh_row(iid)
                self._set_status(
                    f"Converting in sequence: {self._batch_finished + 1}/"
                    f"{self._batch_total} · {row['source'].name}"
                )
            elif kind == "ok":
                _, batch_id, iid, result = event
                if batch_id != self._batch_id:
                    continue
                row = self.rows.get(iid)
                if row is None:
                    continue
                self._batch_finished += 1
                self._batch_success += 1
                row["status"] = "Succeeded"
                row["pdf_path"] = result["path"]
                row["pages"] = result["pages"]
                row["words"] = result["words"]
                row["warnings"] = result["warnings"]
                row["error"] = ""
                row["version"] = row.get("version", 0) + 1
                self._refresh_row(iid)
                if self._selected_iid == iid:
                    self._update_detail()
                    self._request_preview(iid, 1)
                self._refresh_actions()
                self._set_status(
                    f"Converting in sequence: {self._batch_finished}/{self._batch_total}…"
                )
            elif kind == "error":
                _, batch_id, iid, message = event
                if batch_id != self._batch_id:
                    continue
                row = self.rows.get(iid)
                if row is None:
                    continue
                self._batch_finished += 1
                row["status"] = "Failed"
                row["pages"] = None
                row["words"] = None
                row["warnings"] = []
                row["pdf_path"] = None
                row["error"] = message or "Conversion failed"
                row["version"] = row.get("version", 0) + 1
                self._refresh_row(iid)
                if self._selected_iid == iid:
                    self._invalidate_preview("Conversion failed. No preview.")
                    self._update_detail()
                self._refresh_actions()
                self._set_status(
                    f"Converting in sequence: {self._batch_finished}/{self._batch_total}…"
                )
            elif kind == "done":
                _, batch_id = event
                if batch_id != self._batch_id:
                    continue
                self._running = False
                self._refresh_actions()
                rows = list(self.rows.values())
                success = sum(1 for r in rows if r["status"] == "Succeeded")
                failed = sum(1 for r in rows if r["status"] == "Failed")
                if failed:
                    self._set_status(
                        f"Conversion complete. Succeeded: {success}, Failed {failed}."
                        "Retry failed files separately.",
                        error=True,
                    )
                else:
                    self._set_status(f"Conversion complete. Succeeded: {success}, No failures.")
                if self._batch_success > 0:
                    preferences.set_value(OUTPUT_PREF, self._batch_output_text)
                return
        if self._running:
            try:
                self._job_after = self.after(60, self._poll_jobs)
            except tk.TclError:
                self._job_after = None

    def shutdown(self):
        self._closed = True
        self._preview_token += 1
        self._preview_waiting = False
        for attr in ("_job_after", "_preview_after"):
            after_id = getattr(self, attr, None)
            if after_id is not None:
                try:
                    self.after_cancel(after_id)
                except tk.TclError:
                    pass
                setattr(self, attr, None)

    def destroy(self):
        if self.has_active_work():
            return
        self.shutdown()
        super().destroy()


class PdfConvertPage(PdfConvertPanel):
    def __init__(self, parent):
        super().__init__(parent)


class PdfConvertDialog(tk.Toplevel):
    def __init__(self, owner, files=None, output_dir=None, on_close=None):
        super().__init__(owner)
        self.owner = owner
        self._on_close = on_close
        self._closed = False
        self._notified = False
        self.title("Word to PDF")
        screen_w = max(self.winfo_screenwidth(), 640)
        screen_h = max(self.winfo_screenheight(), 480)
        width = min(960, max(640, screen_w - 80))
        height = min(680, max(460, screen_h - 140))
        self.geometry(f"{width}x{height}")
        self.minsize(min(680, width), min(440, height))
        self.transient(owner)
        outer = ttk.Frame(self, padding=10)
        outer.pack(fill="both", expand=True)
        footer = ttk.Frame(outer)
        footer.pack(side="bottom", fill="x", pady=(8, 0))
        self.close_button = ttk.Button(footer, text="Close", command=self.close)
        self.close_button.pack(side="right")
        self.panel = PdfConvertPanel(outer, files=files, output_dir=output_dir)
        self.panel.pack(fill="both", expand=True)
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.update_idletasks()
        try:
            self.focus_set()
        except tk.TclError:
            pass

    def is_busy(self):
        panel = getattr(self, "panel", None)
        if panel is None:
            return False
        checker = getattr(panel, "has_active_work", None)
        if callable(checker):
            try:
                return bool(checker())
            except tk.TclError:
                return False
        return bool(getattr(panel, "_running", False))

    def close(self):
        if self._closed:
            return
        if self.is_busy():
            panel = getattr(self, "panel", None)
            setter = getattr(panel, "_set_status", None)
            if callable(setter):
                setter("Wait for conversion or preview to finish before closing.", error=True)
            try:
                self.deiconify()
                self.lift()
                self.focus_set()
            except tk.TclError:
                return
            return
        self._closed = True
        panel = getattr(self, "panel", None)
        if panel is not None:
            try:
                panel.shutdown()
            except Exception:
                pass
        try:
            super().destroy()
        except tk.TclError:
            pass
        self._notify_closed()

    def destroy(self):
        if not self._closed:
            self.close()
            return
        try:
            super().destroy()
        except tk.TclError:
            pass

    def _notify_closed(self):
        if self._notified:
            return
        self._notified = True
        callback = self._on_close
        self._on_close = None
        if callback is not None:
            try:
                callback()
            except Exception:
                pass
