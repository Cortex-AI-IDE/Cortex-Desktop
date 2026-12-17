"""
secondary_ui.py, Phase 8 secondary UI components
===================================================

- PermissionCard: gates agent loop, user must Accept/Reject (with Allow always → confirm step)
- QuestionCard: interactive question from agent with choices
- TodoSection: task progress display
- ContextBar: token budget / context usage display
"""

from __future__ import annotations
from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QFrame, QWidget, QVBoxLayout, QHBoxLayout, QLabel,
    QPushButton, QLineEdit, QProgressBar, QSizePolicy, QScrollArea, QMenu,
)

from src.ui.tokens import TOKENS as T, CHAT_TOKENS as C


def _tint(hexcol: str, alpha: float) -> str:
    """'#rrggbb' -> 'rgba(r,g,b,alpha)' for a translucent wash of a theme colour."""
    h = hexcol.lstrip("#")
    try:
        r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    except ValueError:
        return "transparent"
    return f"rgba({r},{g},{b},{alpha})"


# PERMISSION CARD  (Deny / Always allow, Allow once in the ▾ menu)
# The gate cards ask about the whole project, not one command.
_GATE_COMMANDS = {
    "project_access": "All file edits in this project, also after a "
                      "restart, until you turn it off in the status bar.",
    "file_edit": "All file edits in this project, until you turn it off in the "
                 "status bar.",
}

# What one "Allow always" click covers (src/core/project_permissions.py). It
# used to cover everything from a single click, so trusting edits silently
# stopped the command prompt too.
_CLASS_LABELS = {"write": "edits", "execute": "commands"}


class PermissionCard(QFrame):
    """
    Gates the agent loop, laid out like Claude Code's desktop card: what the
    AI wants to do, what "Always allow" covers, then Deny and Always allow
    (Ctrl+Shift+Enter), with Allow once in the ▾ menu. After a choice the
    card collapses to one line; there is no banner and no text field, the
    user's next chat message tells the AI what to do instead.

    Emits: allow_once(str), allow_always(str), rejected(str) with request_id.
    """
    allow_once   = pyqtSignal(str)   # request_id
    allow_always = pyqtSignal(str)   # request_id
    rejected     = pyqtSignal(str)   # request_id

    def __init__(self, request_id: str, command: str, warning: str = "",
                 patterns: list[str] | None = None, parent=None,
                 tool_class: str | None = None):
        super().__init__(parent)
        self._rid = request_id
        self._command = command
        self._warning = warning
        if tool_class is None:
            # The gate cards ("project_access", "file_edit") only guard writes.
            tool_class = "write" if command in _GATE_COMMANDS else "execute"
        self._tool_class = tool_class if tool_class in _CLASS_LABELS else "execute"
        self._class_label = _CLASS_LABELS[self._tool_class]
        self._patterns = patterns or ([command] if command and command not in _GATE_COMMANDS else [])
        self._resolved = False
        self._shortcuts: list = []

        # Responsive containment: fill parent width, never overflow
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.setObjectName("permFrame")
        self._style_card(open_=True)
        self._v = QVBoxLayout(self)
        self._v.setContentsMargins(14, 12, 14, 12)
        self._v.setSpacing(8)
        self._build_main(command, warning)

    def _style_card(self, open_: bool) -> None:
        if open_:
            self.setStyleSheet(
                f"QFrame#permFrame {{ background:{T['bg_card']}; border:1px solid {T['border']};"
                f" border-radius:10px; }}")
        else:
            self.setStyleSheet("QFrame#permFrame { background:transparent; border:none; }")

    def _clear(self):
        # hide() first: deleteLater only runs on the next event-loop pass, so
        # the old view stayed drawn under the new one until then.
        while self._v.count():
            it = self._v.takeAt(0)
            if it.widget():
                it.widget().hide()
                it.widget().deleteLater()
            elif it.layout():
                lay = it.layout()
                while lay.count():
                    x = lay.takeAt(0)
                    if x.widget():
                        x.widget().hide()
                        x.widget().deleteLater()

    def _label(self, text: str, color: str, size: int = 12, mono: bool = False,
               weight: int = 400) -> QLabel:
        lbl = QLabel(text)
        lbl.setWordWrap(True)
        lbl.setTextFormat(Qt.TextFormat.PlainText)
        lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        font = f"font-family:{T['font_mono']};" if mono else ""
        lbl.setStyleSheet(f"{font}color:{color};font-size:{size}px;font-weight:{weight};"
                          "background:transparent;border:none;")
        return lbl

    def _button(self, text: str, primary: bool) -> QPushButton:
        b = QPushButton(text)
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        if primary:
            # Light on dark, dark on light: the theme's own text colour as fill.
            b.setStyleSheet(
                f"QPushButton {{ background:{T['text']}; color:{T['bg']}; border:none;"
                f" border-radius:7px; padding:5px 12px; font-size:12px; font-weight:600; }}"
                f"QPushButton:hover {{ background:{T['text_dim']}; }}")
        else:
            b.setStyleSheet(
                f"QPushButton {{ background:rgba(127,127,127,0.18); color:{T['text']}; border:none;"
                f" border-radius:7px; padding:5px 12px; font-size:12px; }}"
                f"QPushButton:hover {{ background:rgba(127,127,127,0.28); }}")
        return b

    def _build_main(self, command: str, warning: str):
        self._clear()
        if warning:
            self._v.addWidget(self._label(warning, T['text'], 13, weight=600))
        # What the AI wants to run, as a code block (gate cards have no command).
        if command and command not in _GATE_COMMANDS:
            code = self._label(command, T['text'], 12, mono=True)
            code.setStyleSheet(code.styleSheet().replace(
                "background:transparent;", f"background:{T['bg']};") +
                "border-radius:6px;padding:8px 10px;")
            self._v.addWidget(code)

        self._v.addWidget(self._label(f"“Always allow {self._class_label}” covers:",
                                      T['muted'], 12))
        if self._patterns:
            for pat in self._patterns:
                self._v.addWidget(self._label(pat, T['text_dim'], 12, mono=True))
        else:
            self._v.addWidget(self._label(_GATE_COMMANDS.get(command, "This kind of action, "
                                          "until you turn it off in the status bar."),
                                          T['text_dim'], 12))

        row = QHBoxLayout()
        row.setSpacing(6)
        row.addStretch()
        deny = self._button("Deny", primary=False)
        always = self._button(f"Always allow {self._class_label}   Ctrl Shift ⏎", primary=True)
        more = self._button("▾", primary=True)
        more.setFixedWidth(30)
        menu = QMenu(more)
        menu.addAction("Allow once", self._choose_once)
        menu.addAction("Always allow", self._choose_always)
        menu.addAction("Deny", self._choose_deny)
        more.setMenu(menu)
        more.setStyleSheet(more.styleSheet() + "QPushButton::menu-indicator { image:none; width:0; }")
        deny.clicked.connect(self._choose_deny)
        always.clicked.connect(self._choose_always)
        row.addWidget(deny)
        row.addWidget(always)
        row.addWidget(more)
        self._v.addLayout(row)

        if not self._shortcuts:
            for seq in ("Ctrl+Shift+Return", "Ctrl+Shift+Enter"):
                sc = QShortcut(QKeySequence(seq), self)
                sc.setContext(Qt.ShortcutContext.WindowShortcut)
                sc.activated.connect(self._choose_always)
                self._shortcuts.append(sc)

    def _choose_once(self):
        if not self._resolved:
            self._resolved_ok("Allowed once", T['green'])
            self.allow_once.emit(self._rid)

    def _choose_always(self):
        if not self._resolved:
            self._resolved_ok("Always allowed", T['green'])
            self.allow_always.emit(self._rid)

    def _choose_deny(self):
        if not self._resolved:
            self._resolved_ok("Denied", T['muted'])
            self.rejected.emit(self._rid)

    def _resolved_ok(self, label: str, color: str):
        """Allowed: the card goes away (the tool row shows what ran). Denied:
        one short grey line. A green multi-line "Allowed once: <command>" was
        left behind after every approval and read as a watermark."""
        self._resolved = True
        for sc in self._shortcuts:
            sc.setEnabled(False)
        self._clear()
        if label != "Denied":
            self.hide()
            self.deleteLater()
            return
        self._style_card(open_=False)
        self._v.setContentsMargins(2, 0, 2, 0)
        what = (self._command if self._command and self._command not in _GATE_COMMANDS
                else self._warning)
        first = (what or "").strip().splitlines()[0] if (what or "").strip() else ""
        line = f"Denied: {first}" if first else "Denied"
        lbl = self._label(line if len(line) <= 90 else line[:87] + "...", T['muted'], 11)
        lbl.setWordWrap(False)
        self._v.addWidget(lbl)

# QUESTION CARD
class _OptionRow(QFrame):
    """One answer: numbered title plus the option's description under it.

    A plain QPushButton showed only the label ("Fix backup.sh", "Just check
    backups") and cannot wrap text, so the description the model sends for
    every option never reached the user, and the choices read as bare
    headings with no way to tell what each one would do."""
    clicked = pyqtSignal()

    def __init__(self, index: int, label: str, description: str = "", parent=None):
        super().__init__(parent)
        self._enabled = True
        self.setObjectName("qOption")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setStyleSheet(
            f"QFrame#qOption {{ background:rgba(255,255,255,0.03); border:1px solid {T['border']};"
            f" border-radius:4px; }}"
            f"QFrame#qOption:hover {{ background:{_tint(C['accent'], 0.12)}; border-color:{C['accent']}; }}"
        )
        v = QVBoxLayout(self)
        v.setContentsMargins(12, 6, 12, 6)
        v.setSpacing(2)
        title = QLabel()
        title.setTextFormat(Qt.TextFormat.PlainText)
        title.setText(f"{index}.  {label}")
        title.setWordWrap(True)
        title.setStyleSheet(f"color:{T['text']};font-size:{T['font_size_xs']};font-weight:600;"
                            f"background:transparent;border:none;")
        v.addWidget(title)
        if description:
            desc = QLabel()
            desc.setTextFormat(Qt.TextFormat.PlainText)
            desc.setText(description)
            desc.setWordWrap(True)
            desc.setStyleSheet(f"color:{T['muted']};font-size:{T['font_size_xs']};"
                               f"background:transparent;border:none;")
            v.addWidget(desc)

    def set_enabled(self, enabled: bool):
        self._enabled = enabled
        self.setCursor(Qt.CursorShape.PointingHandCursor if enabled else Qt.CursorShape.ArrowCursor)

    def mousePressEvent(self, e):
        if self._enabled and e.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(e)


class QuestionCard(QFrame):
    """
    Question from agent with numbered clickable options + custom input.
    Emits: answered(str) with the user's response.
    """
    answered = pyqtSignal(str)

    def __init__(self, question: str, qtype: str = "text",
                 choices: list[dict] | None = None, default: str = "",
                 details: str = "", parent=None):
        super().__init__(parent)
        self._answered = False
        self.setObjectName("questionCard")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.setStyleSheet(
            f"QFrame#questionCard {{ border: 1px solid {C['accent']}; "
            f"border-radius: 6px; background: {_tint(C['accent'], 0.04)}; }}"
        )

        v = QVBoxLayout(self)
        v.setContentsMargins(14, 10, 14, 10)
        v.setSpacing(8)

        # Question text
        q_lbl = QLabel(question)
        q_lbl.setWordWrap(True)
        q_lbl.setStyleSheet(
            f"color:{T['text']};font-size:{T['font_size_sm']};font-weight:500;"
        )
        v.addWidget(q_lbl)

        # Extra context the model sent with the question
        if details:
            d_lbl = QLabel()
            d_lbl.setTextFormat(Qt.TextFormat.PlainText)
            d_lbl.setText(details)
            d_lbl.setWordWrap(True)
            d_lbl.setStyleSheet(f"color:{T['muted']};font-size:{T['font_size_xs']};")
            v.addWidget(d_lbl)

        # Numbered options (if choices provided), each with its description
        if choices:
            for i, choice in enumerate(choices, 1):
                label = choice.get("label", choice.get("value", ""))
                val = choice.get("value", label)
                row_w = _OptionRow(i, label, str(choice.get("description", "") or ""))
                row_w.clicked.connect(lambda v=val: self._on_answer(v))
                v.addWidget(row_w)

        # Custom input row
        row = QHBoxLayout()
        row.setSpacing(6)
        self._input = QLineEdit()
        self._input.setPlaceholderText("Type custom answer..." if choices else "Type your answer...")
        self._input.setText(default)
        self._input.setStyleSheet(
            f"background:{T['bg_card']};border:1px solid {T['border']};"
            f"border-radius:4px;padding:6px 10px;font-size:{T['font_size_xs']};"
            f"color:{T['text']};"
        )
        self._input.returnPressed.connect(lambda: self._on_answer(self._input.text()))
        send_btn = QPushButton("Send")
        send_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        send_btn.setStyleSheet(
            f"background:{T['accent']};border:none;color:#04222a;"
            f"font-size:{T['font_size_xs']};padding:6px 14px;border-radius:4px;font-weight:600;"
        )
        send_btn.clicked.connect(lambda: self._on_answer(self._input.text()))
        row.addWidget(self._input, 1)
        row.addWidget(send_btn)
        v.addLayout(row)

    def _on_answer(self, answer: str):
        if answer.strip() and not self._answered:
            self._answered = True
            self.answered.emit(answer.strip())
            for child in self.findChildren((QPushButton, QLineEdit)):
                child.setEnabled(False)
            for row_w in self.findChildren(_OptionRow):
                row_w.set_enabled(False)


# TODO SECTION  (Flat design, spinner for in_progress, breathing space)
class TodoSection(QFrame):
    """Displays task progress as a collapsible section above input.
    Flat design: no border radius, no card border, 8px outer padding.
    Spinner animation for in_progress items."""

    # Priority sort order
    _PRIORITY = {"in_progress": 0, "pending": 1, "completed": 2}

    def __init__(self, parent=None):
        super().__init__(parent)
        self._items: list[dict] = []
        self._collapsed = True
        self._spinners: list = []  # track active spinners for cleanup

        # Responsive: never force wider than parent
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

        # FLAT DESIGN: no border, no radius, just background
        self.setObjectName("todoSection")
        self.setStyleSheet(f"""
            QFrame#todoSection {{
                background: {T['bg_secondary']};
                border: none;
                border-radius: 0px;
            }}
        """)

        v = QVBoxLayout(self)
        # 8px padding all sides outside
        v.setContentsMargins(8, 8, 8, 8)
        v.setSpacing(0)

        # ── Header row (clickable) ──
        self._head_widget = QWidget()
        self._head_widget.setCursor(Qt.CursorShape.PointingHandCursor)
        self._head_widget.setStyleSheet("background:transparent;border:none;")
        h = QHBoxLayout(self._head_widget)
        h.setContentsMargins(4, 6, 4, 6)
        h.setSpacing(8)

        # Chevron, ▶ collapsed, ▼ expanded
        self._chev = QLabel("▶")
        self._chev.setFixedWidth(14)
        self._chev.setStyleSheet(f"color:{T['mono_muted']};font-size:10px;background:transparent;border:none;")

        # Title, "Tasks" or "Tasks, main_task"
        self._title = QLabel("Tasks")
        self._title.setStyleSheet(
            f"color:{T['text']};font-size:{T['font_size_sm']};font-weight:600;"
            f"background:transparent;border:none;"
        )

        h.addWidget(self._chev)
        h.addWidget(self._title)
        h.addStretch()

        # Progress badge, "2/6" count pill (flat, no radius)
        self._count = QLabel("0/0")
        self._count.setStyleSheet(
            f"background:rgba(124,108,231,0.12);color:{T['think_label']};"
            f"font-size:{T['font_size_xxs']};font-weight:500;"
            f"padding:2px 8px;border-radius:0px;border:1px solid rgba(255,255,255,0.15);"
        )
        h.addWidget(self._count)

        # Expand/collapse chevron button (right side)
        self._expand_btn = QLabel("▼")
        self._expand_btn.setFixedWidth(14)
        self._expand_btn.setStyleSheet(f"color:{T['mono_muted']};font-size:10px;background:transparent;border:none;")
        self._expand_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        h.addWidget(self._expand_btn)

        v.addWidget(self._head_widget)

        # ── Progress bar (thin, only once tasks start completing) ──
        # Was "always visible" with a solid border_dim track: at 0/4 that
        # track rendered as a bare line right under the Tasks header and
        # read as a stray design line (reported 2026-10-20). The track is
        # now a soft wash and the bar stays hidden until there is progress.
        self._progress = QProgressBar()
        self._progress.setMaximum(100)
        self._progress.setValue(0)
        self._progress.setTextVisible(False)
        self._progress.setFixedHeight(3)
        self._progress.setStyleSheet(f"""
            QProgressBar {{
                background: {_tint(T['border_dim'], 0.3)};
                border: 0;
                border-radius: 0px;
                margin: 0 4px;
            }}
            QProgressBar::chunk {{
                background: {T['think_label']};
                border-radius: 0px;
            }}
        """)
        self._progress.setVisible(False)
        v.addWidget(self._progress)

        # ── Body (collapsible todo items) ──
        self._body = QWidget()
        self._body.setStyleSheet("background:transparent;border:none;")
        self._body_layout = QVBoxLayout(self._body)
        self._body_layout.setContentsMargins(4, 8, 4, 4)
        self._body_layout.setSpacing(10)  # breathing space between items
        # Height-capped scroll wrapper: the section lives in the chat FOOTER above the
        # input. Without a cap a long task list makes the footer taller than the panel
        # and pushes input off-screen. Cap here so input stays visible; list scrolls.
        self._body_scroll = QScrollArea()
        self._body_scroll.setWidgetResizable(True)
        self._body_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._body_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._body_scroll.setMaximumHeight(240)
        self._body_scroll.setStyleSheet("background:transparent;border:none;")
        self._body_scroll.setWidget(self._body)
        v.addWidget(self._body_scroll)
        self._body_scroll.setVisible(False)

        # Click-to-toggle: both header and expand button
        self._head_widget.mousePressEvent = lambda e: self._toggle()
        self._expand_btn.mousePressEvent = lambda e: self._toggle()

    def _sync_cap(self):
        """Size the todo scroll wrapper to its content, bounded by ~35% of
        the window height (min 140px). Fixed 240px cut task rows in half on
        tall windows; now all tasks show when space allows, scrolling only
        when the list genuinely can't fit."""
        try:
            win = self.window()
            avail = int(win.height() * 0.35) if win and win.height() > 0 else 240
            cap = max(140, avail)
            need = self._body.sizeHint().height() + 6
            self._body_scroll.setMaximumHeight(max(1, min(need, cap)))
            self._body_scroll.setMinimumHeight(min(need, 140))
        except RuntimeError:
            pass  # silent-ok: the popover was deleted mid-resize

    def _toggle(self):
        self._collapsed = not self._collapsed
        self._body_scroll.setVisible(not self._collapsed)
        self._chev.setText("▶" if self._collapsed else "▼")
        self._expand_btn.setText("▲" if not self._collapsed else "▼")
        if not self._collapsed:
            from PyQt6.QtCore import QTimer
            QTimer.singleShot(0, self._sync_cap)

    def _stop_all_spinners(self):
        """Stop and clean up all active spinners."""
        for sp in self._spinners:
            sp.stop()
            sp.deleteLater()
        self._spinners.clear()

    def set_running(self, running: bool) -> None:
        """Spin in-progress items only while the agent is working.

        A run that ended with a todo still in progress left its spinner
        turning forever, so a finished task looked like it was still running.
        """
        running = bool(running)
        if running == getattr(self, '_running', True):
            return
        self._running = running
        if getattr(self, '_last_todos', None) is not None:
            self.update_todos(self._last_todos, getattr(self, '_last_main_task', ""))

    def update_todos(self, todos: list[dict], main_task: str = ""):
        """Update the todo list. Each todo: {text, done, status}.
        Sorts by priority: in_progress → pending → completed."""
        # Same rows, same title, same running state: nothing to redraw. The AI
        # re-sends identical lists, and each rebuild resized the footer.
        sig = (tuple((t.get("text", ""), t.get("status", ""), bool(t.get("done")))
                     for t in todos), main_task,
               any(t.get("status") == "in_progress" for t in todos) and getattr(self, '_running', True))
        if sig == getattr(self, '_last_sig', None):
            return
        self._last_sig = sig
        self._last_todos, self._last_main_task = list(todos), main_task
        # Stop old spinners
        self._stop_all_spinners()

        # Sort by priority
        self._items = sorted(todos, key=lambda t: self._PRIORITY.get(t.get("status", "pending"), 1))

        # Clear old items
        while self._body_layout.count():
            item = self._body_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        done_count = 0
        for todo in self._items:
            text = todo.get("text", "")
            status = todo.get("status", "pending")
            done = todo.get("done", False) or status == "completed"
            if done:
                done_count += 1

            # ── Task card container: flat design, white border, no radius ──
            row = QWidget()
            row.setObjectName("todoTaskCard")
            row.setStyleSheet(f"""
                QWidget#todoTaskCard {{
                    background: {T['bg_secondary']};
                    border: 1px solid rgba(255,255,255,0.25);
                    border-radius: 0px;
                    padding: 0px;
                }}
            """)
            rl = QHBoxLayout(row)
            rl.setContentsMargins(10, 8, 10, 8)
            rl.setSpacing(10)

            # Status indicator
            if done:
                # Green checkmark
                ind = QLabel("✓")
                ind.setFixedWidth(18)
                ind.setAlignment(Qt.AlignmentFlag.AlignCenter)
                ind.setStyleSheet(f"color:{T['green']};font-size:13px;font-weight:600;background:transparent;border:none;")
                rl.addWidget(ind)
            elif status == "in_progress" and not getattr(self, '_running', True):
                # The run ended with this item open: show it paused, not spinning.
                ind = QLabel("◐")
                ind.setFixedWidth(18)
                ind.setAlignment(Qt.AlignmentFlag.AlignCenter)
                ind.setToolTip("Stopped before this task finished")
                ind.setStyleSheet(f"color:{T['mono_muted']};font-size:13px;background:transparent;border:none;")
                rl.addWidget(ind)
            elif status == "in_progress":
                # NEW: TodoRingSpinner, circle ring with spinning arc inside
                from src.ui.spinner import TodoRingSpinner
                spinner = TodoRingSpinner(18, T.get("think_label", "#a89df0"))
                rl.addWidget(spinner)   # parented before start(), never a window
                spinner.start()
                self._spinners.append(spinner)
            else:
                # Empty circle for pending
                ind = QLabel("○")
                ind.setFixedWidth(18)
                ind.setAlignment(Qt.AlignmentFlag.AlignCenter)
                ind.setStyleSheet(f"color:{T['mono_muted']};font-size:13px;background:transparent;border:none;")
                rl.addWidget(ind)

            # Todo text
            lbl = QLabel(text)
            lbl.setWordWrap(True)
            if done:
                lbl.setStyleSheet(
                    f"color:{T['muted']};font-size:{T['font_size_xs']};"
                    f"text-decoration:line-through;background:transparent;border:none;"
                )
            elif status == "in_progress":
                lbl.setStyleSheet(
                    f"color:{T['text']};font-size:{T['font_size_xs']};font-weight:600;"
                    f"background:transparent;border:none;"
                )
            else:
                lbl.setStyleSheet(
                    f"color:{T['text_dim']};font-size:{T['font_size_xs']};"
                    f"background:transparent;border:none;"
                )
            rl.addWidget(lbl, 1)
            self._body_layout.addWidget(row)

        total = len(self._items)
        self._count.setText(f"{done_count}/{total}")

        # Progress bar: hidden until there is progress, see __init__.
        pct = int(done_count / total * 100) if total > 0 else 0
        self._progress.setValue(pct)
        self._progress.setVisible(pct > 0)

        # Update title
        if main_task:
            self._title.setText(f"Tasks \u2014 {main_task}")
        else:
            self._title.setText("Tasks")

        # Re-fit the height cap to the new task list (deferred, sizeHint is
        # stale until the layout pass for the freshly added rows runs).
        if not self._collapsed:
            from PyQt6.QtCore import QTimer
            QTimer.singleShot(0, self._sync_cap)


# CONTEXT BAR / TOKEN BUDGET
class UpdatePill(QWidget):
    """The small "Update available" row above the chat box.

    Hidden until a check finds a newer version, and it stays after a click:
    the update is not installed until the Store or the package says so.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._notice = None
        row = QHBoxLayout(self)
        row.setContentsMargins(10, 6, 10, 2)
        self._button = QPushButton("Update available")
        self._button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._button.clicked.connect(self._open)
        row.addWidget(self._button)
        inner = QHBoxLayout(self._button)
        inner.setContentsMargins(0, 0, 12, 0)
        inner.addStretch(1)
        self._arrow = QLabel("\u2192")
        self._arrow.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        inner.addWidget(self._arrow)
        self.apply_theme()
        self.hide()

    def apply_theme(self):
        self._button.setStyleSheet(
            f"QPushButton {{ color:{T['text']};background:{T['bg_card']};"
            f"border:none;border-radius:{T['radius_md']};padding:7px 12px;"
            f"text-align:left;font-size:{T['font_size_sm']}; }}"
            f"QPushButton:hover {{ background:{T['bg_hover']}; }}"
        )
        self._arrow.setStyleSheet(
            f"color:{T['muted']};background:transparent;font-size:{T['font_size_sm']};")

    def show_notice(self, notice):
        self._notice = notice
        self._button.setToolTip(notice.tooltip)
        self.show()

    def clear_notice(self):
        self._notice = None
        self.hide()

    def _open(self):
        if self._notice is not None:
            from src.services.update_notice import open_update
            open_update(self._notice)


def _fmt_tokens(n: int) -> str:
    """Window size, short: 128000 -> "128K", 1048576 -> "1M", 1500000 -> "1.5M"."""
    try:
        n = int(n)
    except (TypeError, ValueError):
        return "0"
    if n >= 999_500:  # rounds into the M tier, so say 1M rather than 1000K
        text = f"{n / 1_000_000:.1f}".rstrip("0").rstrip(".")
        return f"{text}M"
    if n >= 1_000:
        return f"{n / 1_000:.0f}K"
    return f"{n:,}"


class ContextBar(QFrame):
    """Displays token budget / context usage.

    Shows what is about to be sent against the window it has to fit in, so the
    number is checkable: "209,552 / 1M · 20%". The breakdown of where those
    tokens went lives in the tooltip.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setStyleSheet(f"background:transparent;border:none;")
        h = QHBoxLayout(self)
        h.setContentsMargins(12, 4, 12, 4)
        h.setSpacing(8)

        self._label = QLabel("Context")
        self._label.setStyleSheet(f"color:{T['muted']};font-size:{T['font_size_xxs']};")
        # Budget meter is the row's only stretch-1 item, so it must stay visible at
        # every percentage: hiding at 0% left three zero-stretch labels sharing slack
        # and "0%" drifted to the middle (2026-10-21). At 0% only the TRACK goes
        # transparent, avoiding the stray dash a tinted border_dim track drew.
        self._bar = QProgressBar()
        self._bar.setMaximum(100)
        self._bar.setValue(0)
        self._bar.setTextVisible(False)
        self._bar.setFixedHeight(4)
        self._style(0.0, T['accent'])
        self._usage = QLabel("0%")
        self._usage.setStyleSheet(f"color:{T['muted']};font-size:{T['font_size_xxs']};")
        self._provider = QLabel("")
        self._provider.setStyleSheet(f"color:{T['mono_muted']};font-size:{T['font_size_xxs']};")
        self._breakdown = ""
        self._base_tip = ""

        h.addWidget(self._label)
        h.addWidget(self._bar, 1)
        h.addWidget(self._usage)
        h.addWidget(self._provider)

    def _style(self, track_alpha: float, chunk: str):
        """One place that knows the meter's track and chunk colours.

        ``track_alpha`` 0.0 is a fully transparent track: the bar keeps its
        width (so the row never reflows) without drawing a visible line.
        """
        self._bar.setStyleSheet(
            f"QProgressBar {{ background:{_tint(T['border_dim'], track_alpha)};border:0;border-radius:2px; }}"
            f"QProgressBar::chunk {{ background:{chunk};border-radius:2px; }}"
        )

    def update_budget(self, used: int, budget: int, provider: str = ""):
        """Update the context budget display."""
        used = max(0, int(used or 0))
        budget = int(budget or 0)
        pct = int(used / budget * 100) if budget > 0 else 0
        self._bar.setValue(min(pct, 100))
        # Never hide the bar (see __init__): at 0% only the track goes
        # transparent, so the label positions are identical at every value.
        if pct > 90:
            self._style(0.3, T['red'])
        elif pct > 70:
            self._style(0.3, T['orange'])
        elif pct == 0:
            self._style(0.0, T['accent'])
        else:
            self._style(0.3, T['accent'])
        # A budget of 1 is the new-chat reset: show a plain 0%, not "0 / 1".
        if budget > 1:
            self._usage.setText(f"{used:,} / {_fmt_tokens(budget)} · {pct}%")
            self._base_tip = f"Context {used:,} of {budget:,} tokens ({pct}%)"
        else:
            self._usage.setText(f"{pct}%")
            self._base_tip = "Context 0 tokens (new chat)"
        self._apply_tooltip()
        if provider:
            self._provider.setText(provider)

    def set_breakdown(self, text: str):
        """Detail lines for the tooltip, from the bridge's own accounting."""
        self._breakdown = text or ""
        self._apply_tooltip()

    def _apply_tooltip(self):
        base = getattr(self, '_base_tip', '')
        tip = f"{base}\n\n{self._breakdown}" if self._breakdown else base
        self.setToolTip(tip)
