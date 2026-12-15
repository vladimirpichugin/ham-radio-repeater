"""Versioned local settings and a separate, portable single-profile format."""

import json
import os
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from tempfile import NamedTemporaryFile

from .archive import ArchiveConfig
from .audio import AudioConfig, VoxConfig
from .hardware import HardwareConfig
from .protection import Limits

_VERSION = 1
_PORTABLE = {"hardware": HardwareConfig, "vox": VoxConfig, "audio": AudioConfig, "limits": Limits}
_LOCAL = {**_PORTABLE, "archive": ArchiveConfig}


@dataclass(frozen=True)
class Profile:
    hardware: HardwareConfig = HardwareConfig()
    vox: VoxConfig = VoxConfig()
    audio: AudioConfig = AudioConfig()
    limits: Limits = Limits()
    archive: ArchiveConfig = ArchiveConfig()

    def __post_init__(self) -> None:
        for name, config in _LOCAL.items():
            if type(getattr(self, name)) is not config:
                raise ValueError(f"Неверный тип раздела «{name}».")


def _name(value: str) -> str:
    if not isinstance(value, str) or not value.isprintable() or value != value.strip():
        raise ValueError("Укажите имя профиля без управляющих символов и пробелов по краям.")
    if not value:
        raise ValueError("Укажите имя профиля.")
    return value


def _unique(pairs: list[tuple[str, object]]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("В JSON повторяется ключ.")
    return result


def _object(value: object, keys: set[str], label: str) -> dict:
    if not isinstance(value, dict) or value.keys() != keys:
        raise ValueError(f"Неверный набор полей в разделе «{label}».")
    return value


def _read(path: Path, keys: set[str]) -> dict:
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=_unique)
    except (UnicodeError, RecursionError, json.JSONDecodeError) as exc:
        raise ValueError("Не удалось прочитать профиль в формате JSON.") from exc
    data = _object(raw, keys | {"version"}, "JSON")
    if type(data["version"]) is not int or data["version"] != _VERSION:
        raise ValueError("Неподдерживаемая версия формата профиля.")
    return data


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Keep the temporary file on the same volume. Windows requires a closed
    # handle before replace. The context manager also cleans up failed writes.
    with NamedTemporaryFile(
        dir=path.parent, mode="w", encoding="utf-8", delete_on_close=False
    ) as stream:
        json.dump({"version": _VERSION, **data}, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
        stream.close()
        os.replace(stream.name, path)


def _decode(raw: object, *, portable: bool) -> Profile:
    schema = _PORTABLE if portable else _LOCAL
    data = _object(raw, set(schema), "профиль")
    sections: dict = {}
    for name, config in schema.items():
        expected = {item.name for item in fields(config)}
        sections[name] = config(**_object(data[name], expected, name))
    return Profile(**sections)


def export_profile(profile: Profile, path: Path) -> None:
    # Explicit allowlist: local paths and retention settings must stay local.
    portable = {k: v for k, v in asdict(profile).items() if k in _PORTABLE}
    _write(path, {"profile": portable})


def import_profile(path: Path) -> Profile:
    return _decode(_read(path, {"profile"})["profile"], portable=True)


class Profiles:
    def __init__(self, path: Path):
        self.path = path
        try:
            data = _read(path, {"current", "items"})
        except FileNotFoundError:
            self.current = "Основной"
            self.items = {self.current: Profile()}
            return
        self.current = _name(data["current"])
        items = data["items"]
        if not isinstance(items, dict) or self.current not in items:
            raise ValueError("Текущий профиль отсутствует в списке.")
        self.items = {_name(k): _decode(v, portable=False) for k, v in items.items()}

    def _commit(self, items: dict[str, Profile], current: str) -> None:
        _write(self.path, {"current": current, "items": {k: asdict(v) for k, v in items.items()}})
        self.items = items
        self.current = current

    def save(self, name: str, profile: Profile) -> None:
        if not isinstance(profile, Profile):
            raise ValueError("Неверный тип профиля.")
        self._commit({**self.items, _name(name): profile}, name)

    def delete(self, name: str) -> None:
        if name not in self.items:
            raise ValueError("Профиль не найден.")
        if len(self.items) == 1:
            raise ValueError("Нельзя удалить последний профиль.")
        items = self.items.copy()
        del items[name]
        self._commit(items, next(iter(items)) if name == self.current else self.current)
