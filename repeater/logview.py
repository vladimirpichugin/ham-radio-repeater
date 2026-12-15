"""Live diagnostic log with full, selectable exception traces."""

import logging
from pathlib import Path

from PySide6.QtCore import QUrl
from PySide6.QtGui import QColor, QDesktopServices, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from .diagnostics import Entry, Journal
from .forms import button, card, label, row


def open_path(path: Path, parent: QWidget | None) -> None:
    if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.absolute()))):
        QMessageBox.warning(parent, "Журнал", f"Не удалось открыть\n{path}")


class LogView(QWidget):
    def __init__(self, journal: Journal):
        super().__init__()
        self.journal = journal
        self._revision = -1
        self._shown: tuple[Entry, ...] = ()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)

        files, box = card()
        path = journal.path
        location = QLineEdit(str(path) if path else "Только в памяти")
        location.setAccessibleName("Файл журнала")
        location.setReadOnly(True)
        location.setToolTip(location.text())
        box.addLayout(row(label("Файл журнала", ""), location))
        self.open_file = button("Открыть файл")
        self.open_folder = button("Открыть папку")
        if path is not None:
            self.open_file.clicked.connect(lambda: open_path(path, self))
            self.open_folder.clicked.connect(lambda: open_path(path.parent, self))
        else:
            self.open_file.setEnabled(False)
            self.open_folder.setEnabled(False)
        self.debug = QCheckBox("Подробный журнал (DEBUG)")
        self.debug.setChecked(journal.debug)
        self.debug.toggled.connect(journal.set_debug)
        actions = row(self.open_file, self.open_folder)
        actions.addStretch()
        actions.addWidget(self.debug)
        box.addLayout(actions)
        layout.addWidget(files)

        events, box = card()
        self.search = QLineEdit()
        self.search.setAccessibleName("Поиск по журналу")
        self.search.setClearButtonEnabled(True)
        self.errors = QCheckBox("Только ошибки")
        self.copy = button("Копировать ошибку")
        self.copy.setToolTip("Копировать последнюю ошибку целиком, независимо от фильтров")
        self.copy.clicked.connect(self._copy)
        box.addLayout(row(label("Поиск", ""), self.search, self.errors, self.copy))
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setAccessibleName("Журнал событий")
        box.addWidget(self.log)
        layout.addWidget(events, 1)
        self.errors.toggled.connect(self._filter)
        self.search.textChanged.connect(self._filter)
        self._filter()

    def _copy(self) -> None:
        error = self.journal.last_error
        if error is not None:
            QApplication.clipboard().setText(error.text)
            QToolTip.showText(self.copy.mapToGlobal(self.copy.rect().center()), "Скопировано")

    def _filter(self) -> None:
        self.log.clear()
        self._shown = ()
        self._revision = -1
        self.refresh()

    def refresh(self) -> None:
        revision = self.journal.revision
        if self._revision == revision:
            return
        self._revision = revision
        query = self.search.text().strip().casefold()
        only_errors = self.errors.isChecked()
        entries = tuple(
            e
            for e in self.journal.entries()
            if (not only_errors or e.level >= logging.ERROR)
            and (not query or query in e.text.casefold())
        )
        self.copy.setEnabled(self.journal.last_error is not None)
        if not entries:
            self.log.setPlaceholderText(
                "Нет подходящих записей." if query or only_errors else "Журнал пуст."
            )
        if self._shown != entries:
            self._update_text(entries)
        self._shown = entries

    def _update_text(self, entries: tuple[Entry, ...]) -> None:
        # A journal revision can evict an old prefix and append a new suffix.
        # Keep the shared entries in place so the operator can read and select
        # a long traceback while the radio is still running.
        old = self._shown
        drop = next((i for i, e in enumerate(old) if entries and e is entries[0]), len(old))
        retained = len(old) - drop
        scroll = self.log.verticalScrollBar()
        top = scroll.value()
        follow = top == scroll.maximum() and not self.log.textCursor().hasSelection()
        doc = self.log.document()
        cursor = QTextCursor(doc)
        if drop:
            if not retained:
                self.log.clear()
            else:
                lines = sum(e.text.count("\n") + 1 for e in old[:drop])
                cut = doc.findBlockByNumber(lines)
                top -= cut.firstLineNumber()
                cursor.setPosition(cut.position(), QTextCursor.MoveMode.KeepAnchor)
                cursor.removeSelectedText()

        # Qt otherwise extends a selection ending at the last character.
        current = self.log.textCursor()
        anchor, position = current.anchor(), current.position()
        restore = current.hasSelection() and current.selectionEnd() == doc.characterCount() - 1
        cursor.movePosition(QTextCursor.MoveOperation.End)
        cursor.beginEditBlock()
        for i in range(retained, len(entries)):
            if i:
                cursor.insertBlock()
            entry = entries[i]
            style = QTextCharFormat()
            if entry.level >= logging.ERROR:
                style.setForeground(QColor("#ad3030"))
            elif entry.level >= logging.WARNING:
                style.setForeground(QColor("#945610"))
            cursor.insertText(entry.text, style)
        cursor.endEditBlock()
        if restore:
            current.setPosition(anchor)
            current.setPosition(position, QTextCursor.MoveMode.KeepAnchor)
            self.log.setTextCursor(current)
        scroll.setValue(scroll.maximum() if follow else max(0, top))
