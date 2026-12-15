import json
from dataclasses import replace

import pytest

from repeater.archive import ArchiveConfig
from repeater.audio import AudioConfig, VoxConfig
from repeater.hardware import HardwareConfig
from repeater.profiles import Profile, Profiles, export_profile, import_profile
from repeater.protection import Limits


@pytest.fixture
def radio_profile(tmp_path):
    return Profile(
        hardware=HardwareConfig("mic", "out", "COM12", "DTR", True, "CTS", True),
        vox=VoxConfig(attack_ms=40, min_ms=500),
        audio=AudioConfig(tx_db=-2, speech_filter=True),
        limits=Limits(duty_percent=40, cooling_seconds=5),
        archive=ArchiveConfig(True, str(tmp_path / "Эфир"), max_mb=200),
    )


def test_create_update_copy_delete_and_reload(tmp_path, radio_profile):
    path = tmp_path / "local" / "profiles.json"
    settings = Profiles(path)
    assert settings.current == "Основной"
    assert settings.items == {"Основной": Profile()}
    assert not path.exists()
    settings.save("Станция", radio_profile)
    settings.save("Копия", settings.items["Станция"])
    settings.save("Станция", Profile())
    settings.delete("Основной")
    restored = Profiles(path)
    assert restored.current == "Станция"
    assert restored.items == {"Станция": Profile(), "Копия": radio_profile}
    restored.delete("Станция")
    assert Profiles(path).current == "Копия"
    with pytest.raises(ValueError):
        restored.delete("Копия")
    with pytest.raises(ValueError):
        restored.delete("Нет")
    assert Profiles(path).items == {"Копия": radio_profile}


@pytest.mark.parametrize("name", ["", " ", " Дом", "Радио ", "a\nb", "a\0b"])
def test_invalid_profile_name_does_not_change_store(tmp_path, name):
    settings = Profiles(tmp_path / "profiles.json")
    with pytest.raises(ValueError):
        settings.save(name, Profile())
    assert not settings.path.exists()
    assert settings.items == {"Основной": Profile()}


def test_export_omits_local_archive_settings(tmp_path, radio_profile):
    path = tmp_path / "station.json"
    export_profile(radio_profile, path)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert set(data) == {"version", "profile"}
    assert set(data["profile"]) == {"hardware", "vox", "audio", "limits"}
    assert import_profile(path) == replace(radio_profile, archive=ArchiveConfig())
    with pytest.raises(ValueError):
        Profiles(path)
    settings = Profiles(tmp_path / "profiles.json")
    settings.save("Дом", radio_profile)
    with pytest.raises(ValueError):
        import_profile(settings.path)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d.update(version=True),
        lambda d: d.update(version=2),
        lambda d: d.update(armed=True),
        lambda d: d["profile"].update(archive={"enabled": True}),
        lambda d: d["profile"].pop("limits"),
        lambda d: d["profile"].update(vox=None),
        lambda d: d["profile"]["hardware"].update(port="not a COM port"),
        lambda d: d["profile"]["hardware"].update(allow_tx=True),
        lambda d: d["profile"]["hardware"].pop("ptt_inverted"),
        lambda d: d["profile"]["limits"].update(duty_percent=101),
        lambda d: d["profile"]["audio"].update(beep=1),
        lambda d: d["profile"]["vox"].update(pre_ms="50"),
    ],
)
def test_invalid_portable_profile_rejected(tmp_path, mutate):
    path = tmp_path / "profile.json"
    export_profile(Profile(), path)
    data = json.loads(path.read_text(encoding="utf-8"))
    mutate(data)
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError):
        import_profile(path)


@pytest.mark.parametrize(
    "contents",
    [
        b"",
        b"\xff\xfe",
        b"[]",
        b'{"version":1,"current":"missing","items":{}}',
        b'{"version":1,"current":null,"items":[]}',
    ],
)
def test_bad_store_never_replaced_on_load(tmp_path, contents):
    path = tmp_path / "profiles.json"
    path.write_bytes(contents)
    with pytest.raises(ValueError):
        Profiles(path)
    assert path.read_bytes() == contents


def test_duplicate_nested_fields_rejected(tmp_path):
    path = tmp_path / "profiles.json"
    Profiles(path).save("Дом", Profile())
    raw = path.read_text(encoding="utf-8").replace('"enabled":', '"enabled": true, "enabled":')
    path.write_text(raw, encoding="utf-8")
    with pytest.raises(ValueError, match="повторяется"):
        Profiles(path)


def test_failed_replace_preserves_file_and_memory(tmp_path, monkeypatch):
    path = tmp_path / "profiles.json"
    settings = Profiles(path)
    settings.save("Радио", Profile())
    original = path.read_bytes()

    def deny_replace(*args):
        raise PermissionError

    monkeypatch.setattr("repeater.profiles.os.replace", deny_replace)
    with pytest.raises(PermissionError):
        settings.save("Дача", Profile())
    with pytest.raises(PermissionError):
        settings.delete("Радио")
    assert settings.current == "Радио"
    assert settings.items == {"Основной": Profile(), "Радио": Profile()}
    assert path.read_bytes() == original
    assert list(tmp_path.iterdir()) == [path]
