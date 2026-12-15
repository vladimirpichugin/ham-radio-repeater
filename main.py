"""Windows entry point for the application and packaged smoke test."""

import logging
import os
import platform
import sys
import threading
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from PySide6.QtCore import QLibraryInfo, QLockFile, Qt, QTimer, QTranslator, qVersion
from PySide6.QtWidgets import QApplication, QMessageBox

from repeater import __version__
from repeater.diagnostics import Journal
from repeater.engine import State
from repeater.logview import open_path
from repeater.profiles import Profiles
from repeater.window import Window

logger = logging.getLogger("repeater.main")


def smoke_test(app: QApplication) -> int:
    with TemporaryDirectory() as tmp, Journal(Path(tmp) / "events.log", debug=True) as journal:
        window = Window(Profiles(Path(tmp) / "profiles.json"), journal)
        deadline = monotonic() + 20
        window.show()
        window.start.click()

        def check():
            if monotonic() >= deadline or not window.session:
                window.close()
                app.exit(1)
            elif window.job is None:
                result = window.session.status
                window.diagnostics.refresh()
                ok = (
                    result.repeated == 1
                    and result.state == State.STOPPED
                    and journal.last_error is None
                    and "DEBUG" in window.diagnostics.log.toPlainText()
                )
                window.close()
                app.exit(0 if ok else 1)
            elif window.session.status.repeated:
                window.stop.click()

        timer = QTimer()
        timer.timeout.connect(check)
        timer.start(50)
        return app.exec()


def run(app: QApplication, folder: Path, journal: Journal) -> int:
    logger.info(
        "DIY HAM Radio Repeater %s. %s %s, Python %s, Qt %s.",
        __version__,
        platform.system(),
        platform.version(),
        platform.python_version(),
        qVersion(),
    )
    try:
        window = Window(Profiles(folder / "profiles.json"), journal)
    except Exception as exc:
        logger.exception("Не удалось запустить приложение.")
        box = QMessageBox()
        box.setWindowTitle("Ошибка запуска")
        box.setIcon(QMessageBox.Icon.Critical)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(f"Проверьте файлы в {folder}.\n{exc}")
        if journal.last_error:
            box.setDetailedText(journal.last_error.text)
        box.setStandardButtons(QMessageBox.StandardButton.Close)
        show = box.addButton("Открыть папку", QMessageBox.ButtonRole.ActionRole)
        box.exec()
        if box.clickedButton() is show:
            open_path(folder, None)
        return 1

    def unexpected(exc_type, exc, tb):
        # This may be a worker thread. Qt dialogs must run on the GUI thread.
        session = window.session
        if session:
            session.stop()
        logger.critical("Необработанное исключение.", exc_info=(exc_type, exc, tb))
        window.failure.emit(str(exc) or exc_type.__name__)

    previous = sys.excepthook, threading.excepthook
    sys.excepthook = unexpected
    threading.excepthook = lambda args: unexpected(
        args.exc_type, args.exc_value, args.exc_traceback
    )
    try:
        app.aboutToQuit.connect(lambda: window.session and window.session.stop())
        window.show()
        return app.exec()
    finally:
        sys.excepthook, threading.excepthook = previous
        logger.info("Приложение закрыто.")


def main() -> int:
    testing = "--self-test" in sys.argv
    if testing:
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    translator = QTranslator()
    if translator.load("qtbase_ru", QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)):
        app.installTranslator(translator)
    if testing:
        return smoke_test(app)

    folder = Path(os.environ["LOCALAPPDATA"]) / "DIYHamRadioRepeater"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        lock = QLockFile(str(folder / "app.lock"))
        if not lock.tryLock(0):
            QMessageBox.warning(
                None,
                "DIY HAM Radio Repeater",
                "Не удалось получить блокировку. Проверьте, не запущена ли другая копия программы.",
            )
            return 1
        with Journal(folder / "events.log", debug="--debug" in sys.argv) as journal:
            return run(app, folder, journal)
    except (ValueError, OSError) as exc:
        QMessageBox.critical(None, "Ошибка запуска", f"Проверьте файлы в {folder}.\n{exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
