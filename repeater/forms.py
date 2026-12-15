"""Profile controls. The hardware mode and preview destination are never persisted."""

from dataclasses import replace

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from .profiles import Profile


def label(text: str, role: str = "hint", *, wrap: bool = False):
    view = QLabel(text)
    view.setTextFormat(Qt.TextFormat.PlainText)
    view.setObjectName(role)
    view.setWordWrap(wrap)
    return view


def button(text: str, role: str = ""):
    view = QPushButton(text)
    view.setObjectName(role)
    return view


def card(title: str = ""):
    frame = QFrame()
    frame.setObjectName("card")
    box = QVBoxLayout(frame)
    box.setContentsMargins(18, 15, 18, 15)
    box.setSpacing(12)
    if title:
        box.addWidget(label(title, "heading"))
    return frame, box


def row(*items: QWidget):
    layout = QHBoxLayout()
    layout.setSpacing(10)
    for widget in items:
        layout.addWidget(widget)
    return layout


def scroll(page: QWidget):
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setFrameShape(QFrame.Shape.NoFrame)
    area.setWidget(page)
    return area


def column():
    page = QWidget()
    layout = QVBoxLayout(page)
    layout.setSpacing(14)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setAlignment(Qt.AlignmentFlag.AlignTop)
    return page, layout


def combo():
    widget = QComboBox()
    widget.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    widget.setMinimumContentsLength(10)
    widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
    widget.currentTextChanged.connect(widget.setToolTip)
    return widget


def choices(widget: QComboBox, options: dict[str, str], selected: str):
    widget.clear()
    widget.addItem("Не выбрано", "")
    for key, name in options.items():
        widget.addItem(name, key)
    if selected and selected not in options:
        widget.addItem(f"Недоступно · {selected}", selected)
    widget.setCurrentIndex(widget.findData(selected))


class Forms:
    def __init__(self):
        self.controls: dict[tuple[str, str], QWidget] = {}
        self.devices = ({}, {}, {})
        self.hardware = self._hardware()
        self.audio = self._audio()
        self.protection = self._protection()
        self.archive = self._archive()

    def _group(self, layout, title, section, fields):
        frame, box = card(title)
        form = QFormLayout()
        form.setVerticalSpacing(9)
        form.setHorizontalSpacing(16)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        for key, caption, spec in fields:
            if isinstance(spec, tuple):
                low, high, unit = spec
                control = QSpinBox()
                control.setRange(low, high)
                control.setSuffix(f" {unit}")
                control.setMinimumWidth(118)
                control.setKeyboardTracking(False)
            elif isinstance(spec, list):
                control = combo()
                for value in spec:
                    control.addItem(value, value)
            elif spec is bool:
                control = QCheckBox()
            else:
                control = spec
            form.addRow(caption, control)
            control.setAccessibleName(caption)
            self.controls[section, key] = control
        box.addLayout(form)
        layout.addWidget(frame)
        return box

    def _hardware(self):
        page, layout = column()
        self.scan = button("Найти устройства")
        self.info = label("Для симуляции оборудование не требуется.", wrap=True)
        layout.addLayout(row(self.scan, self.info))
        self.inputs, self.outputs, self.ports, self.speakers = (combo() for _ in range(4))
        self._group(
            layout,
            "Устройства Windows",
            "hardware",
            [
                ("input_id", "Вход станции · RX", self.inputs),
                ("output_id", "Выход станции · TX", self.outputs),
                ("port", "Порт управления", self.ports),
            ],
        ).addWidget(
            label(
                "WASAPI · 48 кГц · моно или стерео. Совпадающие имена устройств скрыты.", wrap=True
            )
        )
        self._group(
            layout,
            "Управление станцией",
            "hardware",
            [
                ("ptt", "Линия PTT", ["RTS", "DTR"]),
                ("ptt_inverted", "Инверсия PTT", bool),
                ("cos", "Детектор приёма", ["VOX", "CTS", "DCD", "DSR"]),
                ("cos_inverted", "Инверсия COS", bool),
            ],
        )
        preview, box = card("Локальное прослушивание")
        box.addWidget(self.speakers)
        box.addWidget(
            label(
                "Для архива и проверки тона укажите отдельные динамики. При запуске программы выбор сбрасывается.",
                wrap=True,
            )
        )
        layout.addWidget(preview)
        return scroll(page)

    def _audio(self):
        page, layout = column()
        self._group(
            layout,
            "Приём и передача",
            "audio",
            [
                ("rx_db", "Усиление RX", (-24, 24, "дБ")),
                ("tx_db", "Усиление TX", (-24, 24, "дБ")),
                ("speech_filter", "Речевой фильтр 300–3400 Гц", bool),
            ],
        )
        self._group(
            layout,
            "Детектор сообщения",
            "vox",
            [
                ("threshold_db", "Порог VOX", (-60, -10, "dBFS")),
                ("hysteresis_db", "Гистерезис VOX", (0, 12, "дБ")),
                ("attack_ms", "Атака", (20, 500, "мс")),
                ("release_ms", "Задержка закрытия", (200, 5000, "мс")),
                ("pre_ms", "Предзапись", (0, 2000, "мс")),
                ("min_ms", "Минимум сообщения", (100, 2000, "мс")),
                ("max_seconds", "Максимум сообщения", (5, 180, "с")),
            ],
        )
        self.tone = button("Прослушать тон")
        self._group(
            layout,
            "Roger Beep",
            "audio",
            [
                ("beep", "Добавлять сигнал после речи", bool),
                ("beep_hz", "Частота", (300, 3000, "Гц")),
                ("beep_ms", "Длительность", (20, 2000, "мс")),
                ("beep_db", "Пиковый уровень", (-60, -3, "dBFS")),
                ("beep_pause_ms", "Пауза перед тоном", (0, 2000, "мс")),
            ],
        ).addWidget(self.tone)
        return scroll(page)

    def _protection(self):
        page, layout = column()
        self._group(
            layout,
            "Задержки",
            "limits",
            [
                ("pause_ms", "Пауза перед повтором", (100, 5000, "мс")),
                ("lead_ms", "Опережение PTT", (50, 2000, "мс")),
                ("tail_ms", "Удержание PTT", (0, 2000, "мс")),
                ("lockout_ms", "Блокировка RX после передачи", (100, 5000, "мс")),
            ],
        )
        self._group(
            layout,
            "Ограничения передачи",
            "limits",
            [
                ("tot_seconds", "Максимум непрерывного TX", (5, 240, "с")),
                ("duty_percent", "Доля TX за 10 минут", (1, 100, "%")),
                ("cooling_seconds", "Пауза охлаждения", (0, 300, "с")),
            ],
        ).addWidget(
            label(
                "Расчёт ведётся по времени PTT. Слишком длинные сообщения пропускаются. "
                "Проверьте независимый аппаратный TOT станции до подключения.",
                wrap=True,
            )
        )
        return scroll(page)

    def _archive(self):
        page, layout = column()
        self.directory = QLineEdit()
        self.directory.setPlaceholderText("Папка приложения")
        box = self._group(
            layout,
            "Хранение записей RX",
            "archive",
            [
                ("enabled", "Сохранять сообщения в WAV", bool),
                ("max_mb", "Размер архива", (10, 100000, "МиБ")),
                ("days", "Срок хранения", (1, 3650, "дн.")),
                ("directory", "Папка", self.directory),
            ],
        )
        browse = button("Выбрать папку")
        browse.clicked.connect(self._browse)
        box.addWidget(browse)
        box.addWidget(
            label(
                "Симулятор записи не сохраняет. В выбранной папке будет создан каталог DIYHamRadioRepeater.",
                wrap=True,
            )
        )
        frame, files = card("Записи")
        self.recordings = QListWidget()
        self.empty = label("В этом архиве пока нет записей.")
        self.recordings.setMinimumHeight(140)
        self.refresh = button("Обновить список")
        self.play = button("Прослушать")
        self.remove = button("Удалить запись")
        files.addWidget(self.empty)
        files.addWidget(self.recordings)
        files.addLayout(row(self.refresh, self.play, self.remove))
        layout.addWidget(frame)
        self.directory.textChanged.connect(self.recordings.clear)
        self.recordings.currentRowChanged.connect(self._selection)
        self._selection(-1)
        return scroll(page)

    def _selection(self, index: int):
        self.play.setEnabled(index >= 0)
        self.remove.setEnabled(index >= 0)

    def _browse(self):
        path = QFileDialog.getExistingDirectory(self.directory, "Папка для архива")
        if path:
            self.directory.setText(path)

    def fill_devices(self, devices, hardware):
        self.devices = devices
        inputs, outputs, ports = devices
        choices(self.inputs, inputs, hardware.input_id)
        choices(self.outputs, outputs, hardware.output_id)
        choices(self.ports, ports, hardware.port)
        choices(self.speakers, outputs, "")

    def load(self, profile: Profile):
        self.fill_devices(self.devices, profile.hardware)
        for (section, name), control in self.controls.items():
            value = getattr(getattr(profile, section), name)
            if isinstance(control, QComboBox):
                control.setCurrentIndex(control.findData(value))
            elif isinstance(control, QCheckBox):
                control.setChecked(value)
            elif isinstance(control, QSpinBox):
                control.setValue(value)
            elif isinstance(control, QLineEdit):
                control.setText(value)
        self.recordings.clear()

    def profile(self) -> Profile:
        values: dict[str, dict] = {}
        for (section, name), control in self.controls.items():
            if isinstance(control, QComboBox):
                value = control.currentData()
            elif isinstance(control, QCheckBox):
                value = control.isChecked()
            elif isinstance(control, QSpinBox):
                value = control.value()
            elif isinstance(control, QLineEdit):
                value = control.text().strip()
            else:
                raise TypeError(name)
            values.setdefault(section, {})[name] = value
        profile = Profile()
        return Profile(**{k: replace(getattr(profile, k), **v) for k, v in values.items()})

    def threshold(self) -> int | None:
        detector = self.controls["hardware", "cos"]
        threshold = self.controls["vox", "threshold_db"]
        assert isinstance(detector, QComboBox) and isinstance(threshold, QSpinBox)
        return threshold.value() if detector.currentData() == "VOX" else None
