"""Russian control panel. All Qt calls run on the GUI thread."""

import logging
from collections import deque
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from threading import Event
from time import monotonic

from PySide6.QtCore import QEvent, QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QCloseEvent, QDesktopServices, QKeyEvent
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from . import __version__
from .archive import Archive
from .audio import render
from .diagnostics import Journal
from .engine import Session, State, Status
from .forms import Forms, button, card, column, combo, label, row
from .hardware import discover
from .logview import LogView
from .meter import Meters
from .preview import play_local
from .profiles import Profile, Profiles, export_profile, import_profile
from .protection import Budget
from .style import STYLE, icon

logger = logging.getLogger(__name__)
_NAV = ("Обзор", "Оборудование", "Аудио и VOX", "Защита", "Архив", "Профили", "Диагностика")
_TX = {State.KEY, State.PLAY, State.TAIL}
_EMAIL = "vladimir@pichug.in"
_REPOSITORY = "vladimirpichugin/ham-radio-repeater"


def _clock(seconds: float) -> str:
    minutes, s = divmod(int(seconds), 60)
    return f"{minutes // 60:02}:{minutes % 60:02}:{s:02}"


class Window(QMainWindow):
    failure = Signal(str)

    def __init__(self, profiles: Profiles, journal: Journal):
        super().__init__()
        self.journal = journal
        self.failure.connect(self._show_error, Qt.ConnectionType.QueuedConnection)
        self.profiles = profiles
        self.default_archive = profiles.path.parent / "recordings"
        self.budgets = {True: Budget(), False: Budget()}
        self.session: Session | None = None
        self._events: deque[str] = deque(maxlen=400)
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="Repeater")
        self.job: Future | None = None
        self._operation = ""
        self._cancel = Event()
        self._closing = False
        self._began = 0.0
        self.setWindowTitle("DIY HAM Radio Repeater")
        self.setWindowIcon(icon("radio", "#087762", 64))
        self.setStyleSheet(STYLE)
        self.resize(1100, 770)
        self.setMinimumSize(954, 688)
        root = QWidget()
        root.setObjectName("body")
        self.setCentralWidget(root)
        layout = QHBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self._sidebar())
        main = QVBoxLayout()
        main.setContentsMargins(24, 20, 24, 20)
        main.setSpacing(18)
        layout.addLayout(main, 1)
        main.addLayout(self._header())
        self.stack = QStackedWidget()
        main.addWidget(self.stack, 1)
        self.forms = Forms()
        self.diagnostics = LogView(journal)
        for page in (
            self._dashboard(),
            self.forms.hardware,
            self.forms.audio,
            self.forms.protection,
            self.forms.archive,
            self._profiles_page(),
            self.diagnostics,
        ):
            self.stack.addWidget(page)
        self.nav.idClicked.connect(self._navigate)
        self.forms.scan.clicked.connect(self._scan)
        self.forms.tone.clicked.connect(self._tone)
        self.forms.refresh.clicked.connect(self._entries)
        self.forms.play.clicked.connect(self._play)
        self.forms.remove.clicked.connect(self._remove)
        self.profiles_box.activated.connect(self._select)
        self.save.clicked.connect(self._save)
        self._load(profiles.current)
        self._navigate(0)
        self._busy(False)
        bar = self.statusBar()
        bar.messageChanged.connect(lambda text: bar.setVisible(bool(text)))
        bar.hide()
        self._log("Программа запущена.")
        if journal.path is None:
            self._event("Не удалось открыть файл журнала. Ошибки доступны в разделе «Диагностика».")
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.timer.start(50)

    def _sidebar(self):
        rail = QFrame()
        rail.setObjectName("rail")
        rail.setFixedWidth(212)
        layout = QVBoxLayout(rail)
        layout.setContentsMargins(14, 24, 14, 20)
        layout.setSpacing(5)
        mark = QLabel()
        mark.setPixmap(icon("radio", "#4de1c1", 40).pixmap(40))
        brand = label("DIY HAM\nRadio Repeater", "brand")
        layout.addLayout(row(mark, brand))
        layout.addSpacing(28)
        self.nav = QButtonGroup(self)
        for i, title in enumerate(_NAV):
            item = button(title, "nav")
            item.setCheckable(True)
            self.nav.addButton(item, i)
            layout.addWidget(item)
        layout.addStretch()
        version = f"Версия {__version__}"
        self.about = button("О программе", "about")
        self.about.setMenu(self._about_menu(version))
        layout.addWidget(self.about)
        layout.addWidget(label(version, "version"))
        return rail

    def _about_menu(self, version: str) -> QMenu:
        menu = QMenu(self.about)
        menu.setObjectName("aboutMenu")
        menu.installEventFilter(self)
        title = menu.addAction(self.windowTitle())
        font = title.font()
        font.setBold(True)
        title.setFont(font)
        title.setEnabled(False)
        menu.addAction(version).setEnabled(False)
        menu.addAction("Автор: Vladimir Pichugin").setEnabled(False)
        menu.addSeparator()
        mail = menu.addAction(f"Связаться: {_EMAIL}")
        mail.triggered.connect(lambda: self._open_link(f"mailto:{_EMAIL}"))
        github = menu.addAction(f"GitHub: {_REPOSITORY}")
        github.triggered.connect(lambda: self._open_link(f"https://github.com/{_REPOSITORY}"))
        menu.addAction("Копировать адрес почты").triggered.connect(self._copy_email)
        return menu

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        # A popup grabs the keyboard, including the window's emergency shortcut.
        if (
            event.type() == QEvent.Type.KeyPress
            and isinstance(event, QKeyEvent)
            and event.key() == Qt.Key.Key_Escape
            and watched is self.about.menu()
        ):
            self.emergency.click()
        return super().eventFilter(watched, event)

    def _open_link(self, url: str) -> None:
        if not QDesktopServices.openUrl(QUrl(url)):
            logger.warning("Не удалось открыть ссылку %s", url)
            self.statusBar().showMessage(f"Не удалось открыть {url}", 6000)

    def _copy_email(self) -> None:
        QApplication.clipboard().setText(_EMAIL)
        self.statusBar().showMessage("Адрес почты скопирован", 2200)

    def _header(self):
        self.title = label("Обзор", "title")
        self.title.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.profiles_box = combo()
        self.profiles_box.setFixedWidth(154)
        self.profiles_box.setAccessibleName("Текущий профиль")
        self.save = button("Сохранить")
        self.emergency = button("Аварийный стоп", "danger")
        self.emergency.setShortcut("Esc")
        self.emergency.setToolTip("Остановить сеанс и снять PTT (Esc)")
        self.emergency.clicked.connect(lambda: self._stop(emergency=True))
        return row(self.title, self.profiles_box, self.save, self.emergency)

    def _dashboard(self):
        page, layout = column()
        layout.setAlignment(Qt.AlignmentFlag(0))
        frame, box = card()
        self.state = label(State.STOPPED, "big")
        self.state.setWordWrap(True)
        self.state.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.mode = combo()
        self.mode.setFixedWidth(168)
        self.mode.addItem("Симулятор", True)
        self.mode.addItem("Радиостанция", False)
        self.mode.setAccessibleName("Режим работы")
        self.mode.currentIndexChanged.connect(self._mode_changed)
        self.start = button("Запустить", "primary")
        self.start.clicked.connect(self._start)
        self.stop = button("Остановить")
        self.stop.clicked.connect(lambda: self._stop())
        box.addLayout(row(self.state, self.mode, self.start, self.stop))
        self.mode_info = label("")
        box.addWidget(self.mode_info)
        layout.addWidget(frame)
        self.meters = Meters()
        layout.addWidget(self.meters)
        metrics = QHBoxLayout()
        metrics.setSpacing(12)
        self.values = []
        for title in ("Время работы", "Повторено", "Время TX", "Отклонено"):
            tile, child = card()
            child.setSpacing(2)
            child.addWidget(label(title))
            value = label("0", "big")
            self.values.append(value)
            child.addWidget(value)
            metrics.addWidget(tile, 1)
        layout.addLayout(metrics)
        journal, panel = card()
        details = button("Открыть журнал")
        details.clicked.connect(lambda: self._navigate(self.stack.indexOf(self.diagnostics)))
        heading = row(label("События", "heading"))
        heading.addStretch()
        heading.addWidget(details)
        panel.addLayout(heading)
        self.log = QPlainTextEdit()
        self.log.setAccessibleName("События")
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(400)
        self.log.setMinimumHeight(60)
        panel.addWidget(self.log)
        layout.addWidget(journal, 1)
        return page

    def _profiles_page(self):
        page, layout = column()
        frame, box = card("Управление профилями")
        box.addWidget(
            label(
                "При запуске сеанса программа сохраняет профиль. Смена профиля включает симулятор.",
                wrap=True,
            )
        )
        new, copy, delete = button("Новый профиль"), button("Создать копию"), button("Удалить")
        new.clicked.connect(lambda: self._create(Profile()))
        copy.clicked.connect(lambda: self._with_profile(self._create))
        delete.clicked.connect(self._delete)
        box.addLayout(row(new, copy, delete))
        layout.addWidget(frame)
        frame, box = card("Обмен настройками")
        box.addWidget(
            label(
                "Настройки архива остаются на этом компьютере.",
                wrap=True,
            )
        )
        load, dump = button("Импорт из JSON"), button("Экспорт в JSON")
        load.clicked.connect(self._import)
        dump.clicked.connect(lambda: self._with_profile(self._export))
        box.addLayout(row(load, dump))
        layout.addWidget(frame)
        return page

    def _navigate(self, index: int):
        self.nav.button(index).setChecked(True)
        self.title.setText(_NAV[index])
        self.stack.setCurrentIndex(index)
        if index == 0:
            self._display()
        if index == 4 and not self.job:
            self._entries()
        if self.stack.currentWidget() is self.diagnostics:
            self.diagnostics.refresh()

    def _mode_changed(self):
        sim = self.mode.currentData()
        self.mode_info.setText(
            "Симулятор не включает звук, запись в архив и PTT."
            if sim
            else "Перед выходом в эфир проверьте подключение и полярность PTT."
        )
        self.mode_info.setStyleSheet("color: #087762;" if sim else "color: #ad3b30;")
        self.session = None
        self._began = 0.0
        self._display()

    def _load(self, name: str):
        self.name = name
        self.profiles_box.clear()
        self.profiles_box.addItems(list(self.profiles.items))
        self.profiles_box.setCurrentText(name)
        self.forms.load(self.profiles.items[name])
        self.mode.setCurrentIndex(0)
        self._mode_changed()

    def _select(self, index: int):
        name = self.profiles_box.itemText(index)
        if name != self.name and self._can_discard():
            self._load(name)
        else:
            self.profiles_box.setCurrentText(self.name)

    def _can_discard(self) -> bool:
        try:
            if self.forms.profile() == self.profiles.items[self.name]:
                return True
        except ValueError:
            pass
        return self._confirm("Отменить несохранённые изменения профиля?")

    def _confirm(self, message: str) -> bool:
        return (
            QMessageBox.question(
                self,
                "Подтверждение",
                message,
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            == QMessageBox.StandardButton.Yes
        )

    def _error(self, exc: Exception):
        context = self._operation or self.title.text()
        logger.error("Ошибка в разделе «%s».", context, exc_info=exc, stacklevel=2)
        self._show_error(str(exc) or type(exc).__name__)

    def _show_error(self, message: str):
        self._event(f"Ошибка. {message}")
        box = QMessageBox(self)
        box.setWindowTitle("Ошибка")
        box.setIcon(QMessageBox.Icon.Warning)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(message)
        if self.journal.last_error:
            box.setDetailedText(self.journal.last_error.text)
        box.setStandardButtons(QMessageBox.StandardButton.Ok)
        details = box.addButton("Открыть журнал", QMessageBox.ButtonRole.ActionRole)
        box.exec()
        if box.clickedButton() is details:
            self._navigate(self.stack.indexOf(self.diagnostics))

    def _with_profile(self, action):
        try:
            action(self.forms.profile())
        except (ValueError, OSError) as exc:
            self._error(exc)

    def _save(self):
        try:
            profile = self.forms.profile()
            self.profiles.save(self.name, profile)
            self._log(f"Профиль «{self.name}» сохранён")
            self.statusBar().showMessage("Настройки сохранены", 2200)
            return profile
        except (ValueError, OSError) as exc:
            self._error(exc)
            return None

    def _create(self, profile: Profile):
        name, ok = QInputDialog.getText(self, "Новый профиль", "Название профиля")
        name = name.strip()
        if not ok:
            return
        try:
            if name in self.profiles.items:
                raise ValueError("Такой профиль уже есть.")
            if profile != self.forms.profile() and not self._can_discard():
                return
            self.profiles.save(name, profile)
            self._load(name)
        except (ValueError, OSError) as exc:
            self._error(exc)

    def _delete(self):
        if self._confirm(f"Удалить профиль «{self.name}»? Записи останутся в архиве."):
            try:
                self.profiles.delete(self.name)
                self._load(self.profiles.current)
            except (ValueError, OSError) as exc:
                self._error(exc)

    def _import(self):
        name, _ = QFileDialog.getOpenFileName(self, "Импорт профиля", "", "JSON (*.json)")
        if name:
            try:
                self._create(import_profile(Path(name)))
            except (ValueError, OSError) as exc:
                self._error(exc)

    def _export(self, profile: Profile):
        name, _ = QFileDialog.getSaveFileName(
            self, "Экспорт профиля", "profile.json", "JSON (*.json)"
        )
        if name:
            path = Path(name)
            if path.resolve() == self.profiles.path.resolve():
                raise ValueError("Выберите отдельный файл для экспорта.")
            export_profile(profile, path)

    def _archive(self):
        return Archive(self.forms.profile().archive, self.default_archive)

    def _entries(self):
        self.forms.recordings.clear()
        try:
            for path in self._archive().entries():
                item = QListWidgetItem(path.name)
                item.setData(Qt.ItemDataRole.UserRole, path)
                self.forms.recordings.addItem(item)
            self.forms.empty.setVisible(not self.forms.recordings.count())
        except (ValueError, OSError) as exc:
            self._error(exc)

    def _remove(self):
        item = self.forms.recordings.currentItem()
        if item and self._confirm(f"Удалить запись {item.text()}?"):
            try:
                self._archive().delete(item.data(Qt.ItemDataRole.UserRole))
                self._entries()
            except (ValueError, OSError) as exc:
                self._error(exc)

    def _play(self):
        item = self.forms.recordings.currentItem()
        if item:
            path = item.data(Qt.ItemDataRole.UserRole)
            self._with_profile(
                lambda p: self._preview(lambda: Archive(p.archive, self.default_archive).read(path))
            )

    def _tone(self):
        self._with_profile(
            lambda p: self._preview(
                lambda: render(bytes(2), replace(p.audio, beep=True, beep_pause_ms=0))
            )
        )

    def _preview(self, source: Callable[[], bytes]):
        output = self.forms.speakers.currentData()
        station = self.forms.outputs.currentData()
        reserved = {p.hardware.output_id for p in self.profiles.items.values()}
        if not output or not station or output == station or output in reserved:
            self._error(
                ValueError("Выберите динамики, которые не используются для TX ни в одном профиле.")
            )
            return
        self._cancel.clear()
        self._operation = "Прослушивание"
        self._busy(True)
        self.statusBar().showMessage("Нажмите Esc, чтобы остановить прослушивание.")
        logger.debug("Запуск локального прослушивания.")
        self.job = self._pool.submit(lambda: play_local(source(), output, station, self._cancel))

    def _scan(self):
        self._operation = "Поиск устройств"
        logger.debug("Поиск аудиоустройств и COM-портов.")
        self._busy(True)
        self.forms.info.setText("Поиск устройств…")
        self.job = self._pool.submit(discover)

    def _busy(self, busy: bool):
        for i in range(1, self.stack.count()):
            page = self.stack.widget(i)
            if page is not None and page is not self.diagnostics:
                page.setEnabled(not busy)
        for widget in (self.mode, self.profiles_box, self.save, self.start):
            widget.setEnabled(not busy)
        self.stop.setEnabled(busy)
        self.emergency.setEnabled(busy)

    def _start(self):
        if self.job:
            return
        sim = self.mode.currentData()
        profile = self._save()
        if not profile:
            return
        if not sim:
            hw = profile.hardware
            inputs, outputs, ports = self.forms.devices
            if hw.input_id not in inputs or hw.output_id not in outputs or hw.port not in ports:
                self._navigate(1)
                self._error(
                    ValueError(
                        "Нажмите «Найти устройства» и проверьте вход, выход и COM-порт станции."
                    )
                )
                return
            polarity = "обратная" if hw.ptt_inverted else "прямая"
            if not self._confirm(
                f"Разрешить передачу через {hw.port} ({ports[hw.port]})?\n"
                f"Линия PTT {hw.ptt}, полярность {polarity}\n"
                f"Вход RX  {self.forms.inputs.currentText()}\nВыход TX  {self.forms.outputs.currentText()}\n"
                "Проверьте подключение, уровни PTT и аппаратный TOT станции."
            ):
                return
        self._log("Симуляция запущена" if sim else "Запуск с радиостанцией")
        self.session = Session(
            profile, self.budgets[sim], self._log, self.default_archive, simulate=sim
        )
        self._began = monotonic()
        self._busy(True)
        self.job = self._pool.submit(self.session.run)

    def _stop(self, emergency=False):
        self._cancel.set()
        if self.session:
            self.session.stop()
        if self.job:
            self._log("Аварийный останов" if emergency else "Запрошен останов")
            self.statusBar().showMessage("Остановка…")

    def _event(self, message: str):
        self._events.append(f"{datetime.now():%H:%M:%S}   {message}")

    def _log(self, message: str):
        self._event(message)
        logger.info("%s", message, stacklevel=2)

    def _display(self):
        status = self.session.status if self.session else Status(state=State.STOPPED)
        self.state.setText(status.state)
        self.values[1].setText(str(status.repeated))
        current_tx = 0 if status.keyed_at is None else monotonic() - status.keyed_at
        self.values[2].setText(_clock(status.tx_seconds + current_tx))
        self.values[3].setText(str(status.rejected))
        if not self._began:
            self.values[0].setText(_clock(0))
        elif status.state not in (State.STOPPED, State.ERROR):
            self.values[0].setText(_clock(monotonic() - self._began))
        threshold = self.forms.threshold()
        self.meters.display(
            status.rx_db, status.tx_db, threshold, status.detected, status.state in _TX
        )

    def _tick(self):
        while self._events:
            self.log.appendPlainText(self._events.popleft())
        if self.stack.currentIndex() == 0 and self.job:
            self._display()
        if self.stack.currentWidget() is self.diagnostics:
            self.diagnostics.refresh()
        if self.job and self.job.done():
            job, self.job = self.job, None
            self._busy(False)
            self.statusBar().clearMessage()
            if self._closing:
                if error := job.exception():
                    logger.error("Сбой фоновой операции при выходе.", exc_info=error)
                self.close()
                return
            try:
                result = job.result()
                if result is not None:
                    self.forms.fill_devices(result, self.forms.profile().hardware)
                    counts = [len(d) for d in result]
                    self.forms.info.setText(
                        f"Входов {counts[0]}, выходов {counts[1]}, COM-портов {counts[2]}."
                    )
            except Exception as exc:
                self.forms.info.setText("Проверьте подключение устройств.")
                self._error(exc)
            finally:
                self._operation = ""

    def closeEvent(self, event: QCloseEvent):
        if self.job:
            self._closing = True
            self._stop()
            event.ignore()
        elif self._can_discard():
            self.timer.stop()
            self._pool.shutdown(wait=False)
            event.accept()
        else:
            self._closing = False
            event.ignore()
