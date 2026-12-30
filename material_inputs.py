"""Side-by-side prototype and rules inputs for resume and cover letter."""
import tkinter as tk
from tkinter import ttk

import preferences


KIND_RESUME = "resume"
KIND_COVER = "cover"
KINDS = (KIND_RESUME, KIND_COVER)

LABELS = {
    KIND_RESUME: "Resume",
    KIND_COVER: "Cover letter",
}
PROTOTYPE_PREFS = {
    KIND_RESUME: "resume_path",
    KIND_COVER: "cover_path",
}
RULES_PREFS = {
    KIND_RESUME: "application_rules_path",
    KIND_COVER: "cover_rules_path",
}


class MaterialInputs(ttk.Frame):
    """Compact cards with independent enable checks and per-kind files."""

    def __init__(
        self,
        parent,
        on_activate=None,
        on_prototype=None,
        on_rules=None,
        on_use_last=None,
        on_toggle=None,
    ):
        super().__init__(parent)
        self.on_activate = on_activate
        self.on_prototype = on_prototype
        self.on_rules = on_rules
        self.on_toggle = on_toggle
        self._active = KIND_RESUME
        self.kind_var = tk.StringVar(value=self._active)
        self.enabled = {kind: tk.BooleanVar(value=True) for kind in KINDS}
        self.paths = {
            kind: preferences.get(PROTOTYPE_PREFS[kind], "").strip()
            for kind in KINDS
        }
        self.rules = {
            kind: preferences.get(RULES_PREFS[kind], "").strip()
            for kind in KINDS
        }
        self.prototype_vars = {}
        self.rules_vars = {}
        self.cards = {}
        self.checkbuttons = {}
        self.prototype_buttons = {}
        self.rules_buttons = {}
        self.path_entries = {}
        self.rule_entries = {}
        self.path_labels = {}
        self.rule_labels = {}
        self.use_last_button = None
        self.columnconfigure(0, weight=1, uniform="material")
        self.columnconfigure(1, weight=1, uniform="material")
        for column, kind in enumerate(KINDS):
            card = ttk.Labelframe(self, text="", padding=(8, 4))
            card.grid(
                row=0,
                column=column,
                sticky="nsew",
                padx=(0, 4) if column == 0 else (4, 0),
            )
            card.columnconfigure(0, weight=1)
            self.cards[kind] = card
            check = ttk.Checkbutton(
                card,
                text=LABELS[kind],
                variable=self.enabled[kind],
            )
            check.grid(row=0, column=0, sticky="w")
            self.checkbuttons[kind] = check
            prototype_button = ttk.Button(
                card,
                text="Template",
                command=lambda k=kind: self._select_prototype(k),
            )
            prototype_button.grid(
                row=1, column=1, sticky="ew", padx=(6, 0), pady=(4, 2)
            )
            self.prototype_buttons[kind] = prototype_button
            self.prototype_vars[kind] = tk.StringVar(
                value=self.paths[kind] or "Not selected"
            )
            path_entry = ttk.Entry(
                card,
                textvariable=self.prototype_vars[kind],
                state="readonly",
                width=12,
            )
            path_entry.grid(row=1, column=0, sticky="ew", pady=(4, 2))
            self.path_entries[kind] = path_entry
            self.path_labels[kind] = path_entry
            rule_button = ttk.Button(
                card,
                text="Rules",
                command=lambda k=kind: self._select_rules(k),
            )
            rule_button.grid(
                row=2, column=1, sticky="ew", padx=(6, 0), pady=(2, 0)
            )
            self.rules_buttons[kind] = rule_button
            self.rules_vars[kind] = tk.StringVar(
                value=self.rules[kind] or "Not selected"
            )
            rule_entry = ttk.Entry(
                card,
                textvariable=self.rules_vars[kind],
                state="readonly",
                width=12,
            )
            rule_entry.grid(row=2, column=0, sticky="ew", pady=(2, 0))
            self.rule_entries[kind] = rule_entry
            self.rule_labels[kind] = rule_entry
            if kind == KIND_RESUME and on_use_last is not None:
                self.use_last_button = ttk.Button(
                    card, text="Last resume", command=on_use_last
                )
                self.use_last_button.grid(
                    row=0, column=1, sticky="e", padx=(6, 0)
                )
            card.bind(
                "<Button-1>",
                lambda event, k=kind: self.activate(k),
                add="+",
            )
        for kind in KINDS:
            self.enabled[kind].trace_add(
                "write", lambda *_, k=kind: self._enabled_changed(k)
            )
        self._style()
        for kind in KINDS:
            self._scroll_to_end(self.path_entries[kind])
            self._scroll_to_end(self.rule_entries[kind])

    def _scroll_to_end(self, entry):
        entry.xview_moveto(1.0)

    def _enabled_changed(self, kind):
        if self.on_toggle is not None:
            self.on_toggle(kind)

    def _style(self):
        for card in self.cards.values():
            card.configure(text="")

    def _resize_card(self, kind, event):
        return None

    def _select_prototype(self, kind):
        if self.on_prototype is not None:
            self.on_prototype(kind)
        else:
            self.activate(kind)

    def _select_rules(self, kind):
        if self.on_rules is not None:
            self.on_rules(kind)
        else:
            self.activate(kind)

    def current_kind(self):
        value = self.kind_var.get()
        return value if value in KINDS else self._active

    def activate(self, kind):
        if kind not in KINDS:
            return
        changed = kind != self._active
        self._active = kind
        self.kind_var.set(kind)
        if changed:
            self._refresh_rules(kind)
        self._scroll_to_end(self.path_entries[kind])
        self._scroll_to_end(self.rule_entries[kind])
        self._style()
        if self.on_activate is not None:
            self.on_activate(kind)

    def _refresh_rules(self, kind):
        text = preferences.get(RULES_PREFS[kind], "").strip()
        self.rules[kind] = text
        self.rules_vars[kind].set(text or "Not selected")
        self._scroll_to_end(self.rule_entries[kind])

    def path(self, kind):
        if kind not in KINDS:
            return ""
        return self.paths[kind].strip()

    def rules_path(self, kind):
        if kind not in KINDS:
            return ""
        if not self.rules[kind].strip():
            self._refresh_rules(kind)
        return self.rules[kind].strip()

    def set_path(self, kind, path, remember=True):
        if kind not in KINDS:
            return
        text = str(path).strip() if path else ""
        self.paths[kind] = text
        self.prototype_vars[kind].set(text or "Not selected")
        if remember and text:
            preferences.set_value(PROTOTYPE_PREFS[kind], text)
        self.activate(kind)

    def set_rules(self, kind, path, remember=True):
        if kind not in KINDS:
            return
        text = str(path).strip() if path else ""
        self.rules[kind] = text
        self.rules_vars[kind].set(text or "Not selected")
        if remember and text:
            preferences.set_value(RULES_PREFS[kind], text)
        self.activate(kind)
