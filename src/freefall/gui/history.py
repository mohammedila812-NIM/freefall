"""Searchable task history dialog mirroring FreefallApp/HistoryView.swift."""

from __future__ import annotations

from datetime import datetime, timezone

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from .settings_store import HistoryStore, TaskRecord
from .theme import INK_MUTED


def group_label(iso_ts: str, now: datetime | None = None) -> str:
    try:
        dt = datetime.fromisoformat(iso_ts.replace("Z", "+00:00")).astimezone()
    except ValueError:
        return "Earlier"
    ref = (now or datetime.now(timezone.utc)).astimezone()
    delta = (ref.date() - dt.date()).days
    if delta == 0:
        return "Today"
    if delta == 1:
        return "Yesterday"
    return "Earlier"


class HistoryWindow(QDialog):
    """Task history viewer with search, step details, Dry-run replay, and Copy log."""

    replay_requested = Signal(str)

    def __init__(self, store: HistoryStore, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.store = store
        self.setWindowTitle("Freefall History")
        self.resize(760, 500)

        root = QHBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(12)

        left = QVBoxLayout()
        self._search = QLineEdit()
        self._search.setPlaceholderText("Search tasks…")
        self._search.textChanged.connect(self.refresh)
        self._list = QListWidget()
        self._list.setFixedWidth(250)
        self._list.currentItemChanged.connect(self._on_selected)
        left.addWidget(self._search)
        left.addWidget(self._list, 1)

        right = QVBoxLayout()
        self._title = QLabel("<b>Select a task</b>")
        self._meta = QLabel("")
        self._meta.setStyleSheet(f"color: {INK_MUTED}; font-size: 12px;")
        self._detail = QTextEdit()
        self._detail.setReadOnly(True)
        btns = QHBoxLayout()
        self._replay_btn = QPushButton("Replay in Dry-run")
        self._replay_btn.clicked.connect(self._replay)
        self._copy_btn = QPushButton("Copy log")
        self._copy_btn.clicked.connect(self._copy_log)
        btns.addWidget(self._replay_btn)
        btns.addWidget(self._copy_btn)
        btns.addStretch(1)

        right.addWidget(self._title)
        right.addWidget(self._meta)
        right.addWidget(self._detail, 1)
        right.addLayout(btns)

        root.addLayout(left)
        root.addLayout(right, 1)
        self._current: TaskRecord | None = None
        self.refresh()

    def refresh(self) -> None:
        q = self._search.text().strip().lower()
        self._list.clear()
        items = [t for t in self.store.tasks if not q or q in t.title.lower()]
        last_group = None
        for t in items:
            grp = group_label(t.started_at)
            if grp != last_group:
                hdr = QListWidgetItem(f"— {grp} —")
                hdr.setFlags(Qt.ItemFlag.NoItemFlags)
                self._list.addItem(hdr)
                last_group = grp
            item = QListWidgetItem(f"{t.title[:34]} ({t.state})")
            item.setData(Qt.ItemDataRole.UserRole, t.id)
            self._list.addItem(item)
        if not items:
            self._current = None
            self._title.setText("<b>No tasks yet</b>" if not q else "<b>No matching tasks</b>")
            self._meta.setText("")
            self._detail.clear()
            self._replay_btn.setEnabled(False)
            self._copy_btn.setEnabled(False)
        else:
            for row in range(self._list.count()):
                it = self._list.item(row)
                if it.data(Qt.ItemDataRole.UserRole):
                    self._list.setCurrentRow(row)
                    break

    def _on_selected(self, current: QListWidgetItem | None, _prev: QListWidgetItem | None) -> None:
        if current is None:
            return
        tid = current.data(Qt.ItemDataRole.UserRole)
        task = next((t for t in self.store.tasks if t.id == tid), None)
        self._current = task
        self._replay_btn.setEnabled(task is not None)
        self._copy_btn.setEnabled(task is not None)
        if task is None:
            return
        self._title.setText(f"<b>{task.title}</b>")
        self._meta.setText(
            f"{group_label(task.started_at)} · {task.mode} · {task.state} · {len(task.steps)} steps · {task.duration_s:.1f} s"
        )
        lines: list[str] = []
        if task.notes:
            lines.append("Notes: " + " ".join(task.notes))
            lines.append("")
        if task.summary:
            lines.append(f"Result: {task.summary}")
            lines.append("")
        for i, step in enumerate(task.steps, 1):
            lines.append(f"{i}. {step.line}  [{step.status}, {step.total_ms / 1000:.2f} s]")
        self._detail.setPlainText("\n".join(lines) if lines else "No recorded steps.")

    def _replay(self) -> None:
        if self._current:
            self.replay_requested.emit(self._current.title)

    def _copy_log(self) -> None:
        if not self._current:
            return
        log = "\n".join(f"{s.line}\t{s.total_ms / 1000:.2f} s" for s in self._current.steps)
        QApplication.clipboard().setText(log or self._current.title)
