"""Local WAV archive. Only indexed, unmodified recordings are eligible for deletion."""

import hashlib
import io
import os
import re
import sqlite3
import stat
import tempfile
import time
import wave
from collections.abc import Generator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from uuid import uuid4

_NAME = re.compile(r"RX_\d{4}-\d\d-\d\d_\d\d-\d\d-\d\d_\d{6}_[a-f0-9]{12}\.wav")
_RATE = 48_000
_HEADER = 44


@dataclass(frozen=True)
class ArchiveConfig:
    enabled: bool = False
    directory: str = ""
    max_mb: int = 512
    days: int = 30

    def __post_init__(self) -> None:
        if type(self.enabled) is not bool:
            raise ValueError("Неверный флаг архива.")
        if type(self.directory) is not str or "\0" in self.directory:
            raise ValueError("Неверное имя каталога архива.")
        if self.directory and (
            not Path(self.directory).is_absolute() or ".." in Path(self.directory).parts
        ):
            raise ValueError("Укажите полный путь к каталогу архива.")
        if type(self.max_mb) is not int or not 10 <= self.max_mb <= 100_000:
            raise ValueError("Размер архива должен быть от 10 до 100 000 МиБ.")
        if type(self.days) is not int or not 1 <= self.days <= 3650:
            raise ValueError("Срок хранения должен быть от 1 до 3650 дней.")


class Archive:
    def __init__(self, config: ArchiveConfig, default_directory: Path):
        self.config = config
        self.directory = (
            Path(config.directory) / "DIYHamRadioRepeater"
            if config.directory
            else default_directory
        ).absolute()
        self._index = self.directory / "recordings.sqlite3"
        self._limit = config.max_mb * 1024**2

    @contextmanager
    def _database(self, *, create: bool = False) -> Generator[sqlite3.Connection, None, None]:
        if self._index.resolve() != self._index:
            raise OSError("Путь к архиву содержит ссылку или был подменён.")
        new = not self._index.exists()
        if create:
            self.directory.mkdir(parents=True, exist_ok=True)
        elif new:
            raise ValueError("Архив не найден.")
        try:
            with closing(sqlite3.connect(self._index)) as db, db:
                if new:
                    db.execute(
                        "CREATE TABLE recordings "
                        "(name TEXT PRIMARY KEY, created REAL, size INTEGER, digest BLOB)"
                    )
                yield db
        except sqlite3.Error as exc:
            raise OSError(f"Ошибка индекса архива: {exc}") from exc

    def save(self, pcm: bytes) -> Path | None:
        if not self.config.enabled:
            return None
        if not pcm or len(pcm) % 2:
            raise ValueError("Ожидается непустая запись в формате PCM16.")
        if len(pcm) + _HEADER > self._limit:
            raise ValueError("Запись превышает лимит архива.")

        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as wav:
            wav.setparams((1, 2, _RATE, 0, "NONE", "not compressed"))
            wav.writeframes(pcm)
        data = buffer.getvalue()
        now = time.time()
        stamp = datetime.fromtimestamp(now).strftime("%Y-%m-%d_%H-%M-%S_%f")
        path = self.directory / f"RX_{stamp}_{uuid4().hex[:12]}.wav"
        with self._database(create=True) as db:
            with tempfile.NamedTemporaryFile(dir=self.directory, delete_on_close=False) as tmp:
                tmp.write(data)
                tmp.close()
                db.execute(
                    "INSERT INTO recordings VALUES (?, ?, ?, ?)",
                    (path.name, now, len(data), hashlib.sha256(data).digest()),
                )
                # Windows rename and POSIX link both refuse to replace an existing file.
                if os.name == "nt":
                    os.rename(tmp.name, path)
                else:
                    os.link(tmp.name, path)
            db.commit()
            self._prune(db, now)
        return path

    def _prune(self, db: sqlite3.Connection, now: float) -> None:
        cutoff = now - self.config.days * 86_400
        # Don't stat every WAV on every reception. Visit the oldest entries first.
        used = db.execute("SELECT SUM(size) FROM recordings").fetchone()[0]
        rows = db.execute(
            "SELECT name, created, size, digest FROM recordings ORDER BY created, rowid"
        )
        for name, created, size, digest in rows:
            if created >= cutoff and used <= self._limit:
                break
            path = self.directory / name
            if self._verified(path, size, digest) is not None:
                path.unlink()
            db.execute("DELETE FROM recordings WHERE name = ?", (name,))
            used -= size

    def _matches(self, path: Path, size: int) -> bool:
        if path.parent != self.directory or not _NAME.fullmatch(path.name):
            return False
        try:
            info = path.lstat()
            return stat.S_ISREG(info.st_mode) and info.st_size == size
        except FileNotFoundError:
            return False

    def _verified(self, path: Path, size: int, digest: bytes) -> bytes | None:
        if not self._matches(path, size):
            return None
        data = path.read_bytes()
        return data if hashlib.sha256(data).digest() == digest else None

    def entries(self) -> list[Path]:
        if not self._index.exists():
            return []
        with self._database() as db:
            return [
                self.directory / name
                for name, size in db.execute(
                    "SELECT name, size FROM recordings ORDER BY rowid DESC"
                )
                if self._matches(self.directory / name, size)
            ]

    def _check(self, db: sqlite3.Connection, path: Path) -> bytes:
        row = db.execute(
            "SELECT size, digest FROM recordings WHERE name = ?", (path.name,)
        ).fetchone()
        data = self._verified(path, *row) if row else None
        if data is None:
            raise ValueError("Запись отсутствует в архиве или была изменена.")
        return data

    def read(self, path: Path) -> bytes:
        with self._database() as db:
            data = self._check(db, path)
            with wave.open(io.BytesIO(data), "rb") as wav:
                return wav.readframes(wav.getnframes())

    def delete(self, path: Path) -> None:
        with self._database() as db:
            self._check(db, path)
            path.unlink()
            db.execute("DELETE FROM recordings WHERE name = ?", (path.name,))
