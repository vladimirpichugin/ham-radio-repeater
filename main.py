"""Windows entry point for the application and packaged smoke test."""

import logging
import os
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from PySide6.QtCore import QLibraryInfo, QLockFile, QTimer, QTranslator
from PySide6.QtWidgets import QApplication, QMessageBox

from repeater.engine import State
from repeater.profiles import Profiles
from repeater.window import Window


def smoke_test(app: QApplication) -> int:
    with TemporaryDirectory() as tmp:
        window = Window(Profiles(Path(tmp) / "profiles.json"))
        deadline = monotonic() + 20
        window.show()
        window.start.click()

        def check():
            if monotonic() >= deadline or not window.session:
                window.close()
                app.exit(1)
            elif window.job is None:
                result = window.session.status
                ok = result.repeated == 1 and result.state == State.STOPPED
                window.close()
                app.exit(0 if ok else 1)
            elif window.session.status.repeated:
                window.stop.click()

        timer = QTimer()
        timer.timeout.connect(check)
        timer.start(50)
        return app.exec()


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
        log = RotatingFileHandler(
            folder / "events.log", maxBytes=1_000_000, backupCount=4, encoding="utf-8"
        )
        logging.basicConfig(
            level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", handlers=[log]
        )
        window = Window(Profiles(folder / "profiles.json"))
    except (ValueError, OSError) as exc:
        QMessageBox.critical(None, "Ошибка запуска", f"Проверьте файлы в {folder}.\n{exc}")
        return 1

    def unexpected(exc_type, exc, tb):
        if window.session:
            window.session.stop()
        logging.error("Ошибка интерфейса", exc_info=(exc_type, exc, tb))
        QMessageBox.critical(window, "Сеанс прерван", str(exc))

    sys.excepthook = unexpected
    app.aboutToQuit.connect(lambda: window.session and window.session.stop())
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
