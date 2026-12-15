"""Offscreen Qt interaction tests. The only radio in these tests is a simulator."""

import os
import tomllib
from dataclasses import replace
from pathlib import Path
from time import monotonic

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QCheckBox, QLabel, QSpinBox

from repeater import __version__, window
from repeater.archive import Archive, ArchiveConfig
from repeater.diagnostics import Journal
from repeater.engine import State
from repeater.hardware import HardwareConfig
from repeater.profiles import Profile, Profiles

DEVICES = ({"mic": "Вход"}, {"tx": "Станция", "local": "Динамики"}, {"COM1": "USB (COM1)"})
HARDWARE = HardwareConfig(input_id="mic", output_id="tx", port="COM1")


@pytest.fixture(scope="module")
def app():
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    return QApplication.instance() or QApplication([])


@pytest.fixture
def ui(app, monkeypatch, tmp_path):
    profiles = Profiles(tmp_path / "profiles.json")
    monkeypatch.setattr(window, "discover", lambda: DEVICES)
    monkeypatch.setattr(window, "play_local", lambda *args: pytest.fail("Unexpected playback"))
    monkeypatch.setattr("repeater.engine.Radio", lambda *args: pytest.fail("Radio opened"))
    with Journal(tmp_path / "events.log") as journal:
        panel = window.Window(profiles, journal)
        panel.show()
        try:
            yield panel
        finally:
            monkeypatch.setattr(panel, "_can_discard", lambda: True)
            panel.close()
            idle(panel)


def idle(panel):
    deadline = monotonic() + 4
    while panel.job and monotonic() < deadline:
        QTest.qWait(20)
    assert panel.job is None


def test_open_all_pages_and_emergency_stop(ui):
    assert ui.mode.currentData() is True
    assert ui.forms.profile() == Profile()
    for i in range(ui.stack.count()):
        ui.nav.button(i).click()
        assert ui.stack.currentIndex() == i
    ui.nav.button(0).click()
    ui.start.click()
    assert not ui.forms.scan.isEnabled()
    assert not ui.start.isEnabled()
    assert ui.session.simulate
    ui.nav.button(ui.stack.indexOf(ui.diagnostics)).click()
    assert ui.diagnostics.debug.isEnabled()
    ui.diagnostics.debug.click()
    assert ui.journal.debug
    assert "Симуляция запущена" in ui.diagnostics.log.toPlainText()
    ui.nav.button(3).click()
    ui.emergency.click()
    idle(ui)
    assert ui.session.status.state == State.STOPPED
    assert ui.session.cancelled.is_set()
    assert ui.start.isEnabled()
    assert ui.forms.scan.isEnabled()


def test_about_menu_version_contacts_and_link_failure(ui, monkeypatch):
    with (Path(__file__).parents[1] / "pyproject.toml").open("rb") as f:
        project = tomllib.load(f)["project"]
    assert project["version"] == __version__
    version = ui.findChild(QLabel, "version")
    assert version.text() == f"Версия {__version__}"
    assert ui.about.text() == "О программе"
    assert ui.about.y() < version.y()
    actions = [item for item in ui.about.menu().actions() if not item.isSeparator()]
    assert [item.text() for item in actions[:3]] == [
        "DIY HAM Radio Repeater",
        version.text(),
        "Автор: Vladimir Pichugin",
    ]
    assert all(not item.isEnabled() for item in actions[:3])
    mail, github, copy = actions[3:]
    assert mail.text() == "Связаться: vladimir@pichug.in"
    assert github.text() == "GitHub: vladimirpichugin/ham-radio-repeater"
    urls = []
    monkeypatch.setattr(
        window.QDesktopServices,
        "openUrl",
        lambda url: urls.append(url.toString()) or len(urls) == 1,
    )
    mail.trigger()
    github.trigger()
    assert urls == [
        "mailto:vladimir@pichug.in",
        "https://github.com/vladimirpichugin/ham-radio-repeater",
    ]
    assert "Не удалось открыть" in ui.statusBar().currentMessage()
    copy.trigger()
    assert QApplication.clipboard().text() == project["authors"][0]["email"]
    assert urls[1] == project["urls"]["Repository"]


def test_about_menu_keeps_emergency_shortcut_during_session(ui):
    ui.start.click()
    assert ui.about.isEnabled()
    menu = ui.about.menu()
    menu.popup(ui.about.mapToGlobal(ui.about.rect().topLeft()))
    assert menu.isVisible()
    QTest.keyClick(menu, Qt.Key.Key_Escape)
    assert not menu.isVisible()
    assert ui.session.cancelled.is_set()
    idle(ui)


def test_failed_device_search_offers_log_and_preserves_original_trace(ui, monkeypatch):
    def broken_scan():
        raise OSError("Сбой перечисления устройств")

    details = []

    def inspect_error(box):
        details.append(box.detailedText())
        next(b for b in box.buttons() if b.text() == "Открыть журнал").click()

    monkeypatch.setattr(window, "discover", broken_scan)
    monkeypatch.setattr(window.QMessageBox, "exec", inspect_error)
    ui.forms.scan.click()
    ui.nav.button(0).click()
    idle(ui)
    assert len(details) == 1
    assert "in broken_scan" in details[0]
    assert "Поиск устройств" in details[0]
    assert "OSError: Сбой перечисления устройств" in details[0]
    assert ui.stack.currentWidget() is ui.diagnostics
    ui.diagnostics.errors.click()
    assert ui.diagnostics.log.toPlainText() == details[0]


def test_save_fields_and_load_another_profile_always_disarms(ui):
    forms = ui.forms
    forms.load(Profile(hardware=HARDWARE))
    ui.mode.setCurrentIndex(1)
    forms.scan.click()
    idle(ui)
    assert forms.outputs.currentText() == "Станция"
    assert forms.profile().hardware == HARDWARE
    field = forms.controls["limits", "tot_seconds"]
    beep = forms.controls["audio", "beep"]
    assert isinstance(field, QSpinBox) and isinstance(beep, QCheckBox)
    field.setValue(20)
    beep.setChecked(True)
    ui.save.click()
    saved = Profiles(ui.profiles.path).items[ui.name]
    assert saved.limits.tot_seconds == 20
    assert saved.audio.beep
    ui.profiles.save("Новый", Profile())
    ui._load("Новый")
    assert ui.mode.currentData()
    assert forms.profile() == Profile()


def test_no_hardware_without_discovery_and_explicit_confirmation(ui, monkeypatch):
    errors, dialogs = [], []
    monkeypatch.setattr(ui, "_error", errors.append)
    monkeypatch.setattr(ui, "_confirm", lambda text: dialogs.append(text) or False)
    ui.forms.load(Profile(hardware=HARDWARE))
    ui.mode.setCurrentIndex(1)
    ui.start.click()
    assert ui.job is None
    assert errors and not dialogs
    ui.forms.scan.click()
    idle(ui)
    ui.start.click()
    assert ui.job is None
    assert "USB (COM1)" in dialogs[0]


def test_preview_isolated_from_active_and_saved_tx_routes(ui, monkeypatch):
    played, errors = [], []
    monkeypatch.setattr(ui, "_error", errors.append)
    monkeypatch.setattr(window, "play_local", lambda *args: played.append(args))
    forms = ui.forms
    forms.fill_devices(DEVICES, HARDWARE)
    forms.speakers.setCurrentIndex(1)
    forms.tone.click()
    assert errors and not ui.job
    forms.speakers.setCurrentIndex(2)
    forms.tone.click()
    idle(ui)
    assert len(played) == 1
    assert played[0][1:3] == ("local", "tx")
    ui.profiles.save("Другой", Profile(hardware=replace(HARDWARE, output_id="local")))
    forms.tone.click()
    assert len(errors) == 2 and not ui.job


def test_archive_list_and_confirmed_delete(ui, monkeypatch):
    archive = Archive(ArchiveConfig(enabled=True), ui.default_archive)
    path = archive.save(bytes(960))
    assert path is not None
    ui.nav.button(4).click()
    assert ui.forms.recordings.count() == 1
    ui.forms.recordings.setCurrentRow(0)
    monkeypatch.setattr(ui, "_confirm", lambda text: False)
    ui.forms.remove.click()
    assert path.is_file()
    monkeypatch.setattr(ui, "_confirm", lambda text: True)
    ui.forms.remove.click()
    assert not path.exists()
    assert ui.forms.recordings.count() == 0
