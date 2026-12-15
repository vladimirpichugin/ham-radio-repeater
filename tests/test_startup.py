"""Check the first launch failure and the two exception hooks without a live station."""

import sys
import threading
from unittest.mock import Mock

import pytest
from PySide6.QtWidgets import QApplication

import main
from repeater.diagnostics import Journal


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


def test_damaged_profile_is_logged_before_window_creation(app, tmp_path, monkeypatch):
    profile = tmp_path / "profiles.json"
    profile.write_text("{", encoding="utf-8")
    details = []
    monkeypatch.setattr(main.QMessageBox, "exec", lambda box: details.append(box.detailedText()))
    path = tmp_path / "events.log"
    with Journal(path) as journal:
        assert main.run(app, tmp_path, journal) == 1
        assert journal.last_error and details == [journal.last_error.text]
    assert "JSONDecodeError" in path.read_text(encoding="utf-8")
    assert profile.read_text(encoding="utf-8") == "{"


def test_exception_hooks_stop_the_session_and_restore_handlers(tmp_path, monkeypatch):
    panel = Mock()
    monkeypatch.setattr(main, "Window", lambda *_: panel)
    previous = sys.excepthook, threading.excepthook

    def simulate():
        try:
            raise RuntimeError("Ошибка интерфейса")
        except RuntimeError as exc:
            sys.excepthook(type(exc), exc, exc.__traceback__)
        threading.excepthook(
            threading.ExceptHookArgs(
                (OSError, OSError("Обрыв USB"), None, threading.current_thread())
            )
        )
        return 0

    fake = Mock()
    fake.exec.side_effect = simulate
    with Journal(tmp_path / "events.log") as journal:
        assert main.run(fake, tmp_path, journal) == 0
        assert panel.session.stop.call_count == 2
        assert panel.failure.emit.call_count == 2
        assert journal.last_error and "Обрыв USB" in journal.last_error.text
        assert any("RuntimeError: Ошибка интерфейса" in e.text for e in journal.entries())
    assert (sys.excepthook, threading.excepthook) == previous
