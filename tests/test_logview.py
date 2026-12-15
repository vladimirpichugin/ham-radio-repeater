import logging
import os
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication

from repeater import logview
from repeater.diagnostics import Journal
from repeater.style import STYLE

LOG = logging.getLogger("repeater.test")


@pytest.fixture(scope="module")
def app():
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    return QApplication.instance() or QApplication([])


@pytest.fixture
def view(app):
    with Journal() as journal:
        page = logview.LogView(journal)
        page.setStyleSheet(STYLE)
        page.resize(694, 560)
        page.show()
        app.processEvents()
        try:
            yield page
        finally:
            page.close()


def test_open_local_file_and_folder_and_warn_on_failure(app, tmp_path, monkeypatch):
    path = tmp_path / "Журнал #1.log"
    opened, errors = [], []
    monkeypatch.setattr(
        logview.QDesktopServices, "openUrl", lambda url: opened.append(url) or len(opened) == 1
    )
    monkeypatch.setattr(logview.QMessageBox, "warning", lambda *args: errors.append(args[-1]))
    with Journal(path) as journal:
        page = logview.LogView(journal)
        page.open_file.click()
        assert not errors
        page.open_folder.click()
        page.close()
    assert all(url.isLocalFile() for url in opened)
    assert [Path(url.toLocalFile()) for url in opened] == [path, tmp_path]
    assert len(errors) == 1 and str(tmp_path) in errors[0]


def test_debug_logging_without_a_file(view):
    assert not view.open_file.isEnabled() and not view.open_folder.isEnabled()
    assert not view.copy.isEnabled()
    view.debug.click()
    assert view.journal.debug
    LOG.debug("Подробности")
    view.debug.click()
    LOG.debug("Скрыто")
    view.refresh()
    assert "Подробности" in view.log.toPlainText()
    assert "Скрыто" not in view.log.toPlainText()


def test_search_filters_whole_exceptions_copy_always_uses_latest_error(view):
    LOG.warning("Предупреждение")
    LOG.error("Предыдущая ошибка")
    try:
        raise OSError("Устройство отключено")
    except OSError:
        LOG.exception("Недоступен порт")
    LOG.info("Остановка")
    view.refresh()
    assert "Остановка" in view.log.toPlainText()
    view.errors.click()
    assert "Предыдущая ошибка" in view.log.toPlainText()
    assert "Предупреждение" not in view.log.toPlainText()
    view.search.setText("уСТРОЙСТВО")
    trace = view.journal.last_error.text
    assert "Traceback" in trace and "Недоступен порт" in trace
    assert view.log.toPlainText() == trace
    view.search.setText("Ничего не найдено")
    assert not view.log.toPlainText()
    view.copy.click()
    assert QApplication.clipboard().text() == trace
    view.search.clear()
    assert trace in view.log.toPlainText()


def test_no_updates_without_changes_and_follow_latest_only_at_bottom(app, view):
    for i in range(80):
        LOG.info("Событие %d", i)
    view.refresh()
    app.processEvents()
    bar = view.log.verticalScrollBar()
    assert bar.value() == bar.maximum() > 0
    revision = view.log.document().revision()
    view.refresh()
    assert revision == view.log.document().revision()
    bar.setValue(8)
    LOG.info("Ещё одна запись")
    view.refresh()
    assert bar.value() == 8
    bar.setValue(bar.maximum())
    LOG.info("Новое событие")
    view.refresh()
    assert bar.value() == bar.maximum()


def test_multiline_eviction_keeps_visible_record_and_selection(app, view):
    LOG.error("Первая запись\nещё строка\nпоследняя строка")
    for i in range(399):
        LOG.info("Строка %03d", i)
    view.refresh()
    app.processEvents()
    view.log.setTextCursor(view.log.document().find("Строка 102"))
    assert view.log.textCursor().selectedText() == "Строка 102"
    top = view.log.firstVisibleBlock().text()
    LOG.info("Новая запись")
    view.refresh()
    app.processEvents()
    assert view.log.firstVisibleBlock().text() == top
    assert view.log.textCursor().selectedText() == "Строка 102"
    assert view.log.toPlainText() == "\n".join(e.text for e in view.journal.entries())


def test_selection_at_end_does_not_extend_when_log_grows(view):
    LOG.info("Последняя")
    view.refresh()
    view.log.selectAll()
    before = view.log.textCursor().selectedText()
    LOG.info("Следующая")
    view.refresh()
    assert view.log.textCursor().selectedText() == before
