import logging
from threading import Thread

from repeater import diagnostics
from repeater.diagnostics import Journal

LOG = logging.getLogger("repeater.test")


def test_utf8_traceback_from_worker_survives_restart(tmp_path):
    path = tmp_path / "events.log"

    def fail():
        try:
            raise OSError("Не отвечает COM7")
        except OSError:
            LOG.exception("Проверка порта")

    with Journal(path) as journal:
        thread = Thread(name="serial", target=fail)
        thread.start()
        thread.join()
        last = journal.last_error
        assert last and last.level == logging.ERROR
        assert "[serial] repeater.test:" in last.text
        assert "Traceback" in last.text and "in fail" in last.text
        LOG.info("Завершено")
    assert path.read_text(encoding="utf-8").count("Traceback") == 1
    with Journal(path) as reopened:
        assert reopened.last_error == last
        assert len(reopened.entries()) == 2


def test_debug_does_not_leak_to_next_launch(tmp_path):
    path = tmp_path / "events.log"
    logger = logging.getLogger("repeater")
    previous = logger.level
    with Journal(path, debug=True) as journal:
        LOG.debug("Приём начат")
        journal.set_debug(False)
        LOG.debug("После отключения")
    assert previous == logger.level
    with Journal(path):
        LOG.debug("При перезапуске")
    text = path.read_text(encoding="utf-8")
    assert "Приём начат" in text
    assert "После отключения" not in text and "При перезапуске" not in text


def test_paths_and_device_ids_redacted_in_exception_and_file(tmp_path):
    path = tmp_path / "events.log"
    user_path = r"C:\Users\sample_user\AppData\Local"
    device = "{12345678-90ab-cdef-1234-123456789012}"
    with Journal(path) as journal:
        try:
            raise OSError(f"{user_path} {device}")
        except OSError:
            LOG.exception("Файл %r", user_path)
        assert journal.last_error
        text = journal.last_error.text
        assert "sample_user" not in text and device not in text
        assert "AppData" in text and "OSError" in text
    assert path.read_text(encoding="utf-8").strip() == text


def test_locked_destination_keeps_memory_diagnostics(tmp_path):
    with Journal(tmp_path) as journal:  # Existing directory cannot be opened for appending.
        assert journal.path is None
        assert journal.last_error and "на диск" in journal.last_error.text
        LOG.info("Приём")
        assert "Приём" in journal.entries()[-1].text


def test_failed_rollover_is_reported_without_recursion(tmp_path, monkeypatch):
    def fail(*args):
        raise OSError("Диск заполнен")

    monkeypatch.setattr(diagnostics, "_MAX_BYTES", 10)
    monkeypatch.setattr(diagnostics._LogFile, "doRollover", fail)
    with Journal(tmp_path / "events.log") as journal:
        LOG.info("one")
        LOG.info("two")
    assert journal.last_error and "Диск заполнен" in journal.last_error.text
    assert len(journal.entries()) == 3


def test_recent_errors_can_be_read_across_rotation(tmp_path, monkeypatch):
    monkeypatch.setattr(diagnostics, "_MAX_BYTES", 170)
    path = tmp_path / "events.log"
    with Journal(path):
        LOG.error("Не удалось открыть вход")
        LOG.info("Запуск нового сеанса")
    assert path.with_name("events.log.1").exists()
    with Journal(path) as journal:
        assert len(journal.entries()) == 2
        assert journal.last_error and "открыть вход" in journal.last_error.text
