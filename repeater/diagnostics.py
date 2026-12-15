"""Application log shared by the diagnostics panel and the rotating Windows log."""

import logging
import re
import sys
from collections import deque
from dataclasses import dataclass
from logging.handlers import QueueListener, RotatingFileHandler
from pathlib import Path
from queue import Full, Queue

_APP = logging.getLogger("repeater")
_HEADER = re.compile(
    r"(?m)^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d{3} (DEBUG|INFO|WARNING|ERROR|CRITICAL) "
)
_USER = re.compile(r"""(?i)([a-z]:[\\/]+Users[\\/]+)[^\\/\r\n"']+""")
_GUID = re.compile(r"(?i)\{[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}\}")
_MAX_BYTES = 1_000_000


def _redact(text: str) -> str:
    return _GUID.sub("{…}", _USER.sub(r"\1<user>", text))


@dataclass(frozen=True)
class Entry:
    level: int
    text: str


class _LogFile(RotatingFileHandler):
    """Report a write failure in memory without logging back to the failed file."""

    def __init__(self, path: Path, journal: "Journal"):
        super().__init__(path, maxBytes=_MAX_BYTES, backupCount=4, encoding="utf-8")
        self.journal = journal
        self._reported = False

    def handleError(self, record):
        if not self._reported:
            self._reported = True
            self.journal.file_error()


class Journal(logging.Handler):
    """Keep complete exceptions together. Disk I/O stays off the radio thread."""

    def __init__(self, path: Path | None = None, *, debug: bool = False):
        super().__init__()
        self.setFormatter(
            logging.Formatter(
                "%(asctime)s %(levelname)s [%(threadName)s] %(name)s:%(lineno)d %(message)s"
            )
        )
        self.path = path
        self.last_error: Entry | None = None
        self.revision = 0
        self._entries: deque[Entry] = deque(maxlen=400)
        self._queue: Queue[logging.LogRecord] = Queue(maxsize=256)
        self._listener: QueueListener | None = None
        self._previous_level = _APP.level
        self._debug = debug

    @property
    def debug(self):
        return self._debug

    def set_debug(self, enabled: bool):
        self._debug = enabled
        _APP.setLevel(logging.DEBUG if enabled else logging.INFO)
        _APP.info("Подробный журнал %s", "включён" if enabled else "выключен")

    def __enter__(self):
        if self.path is not None:
            self._restore()
            try:
                self._disk = _LogFile(self.path, self)
            except OSError:
                self.path = None
                self.file_error()
            else:
                self._listener = QueueListener(self._queue, self._disk)
                self._listener.start()
        self._previous_level = _APP.level
        _APP.setLevel(logging.DEBUG if self.debug else logging.INFO)
        _APP.addHandler(self)
        return self

    def __exit__(self, *exc):
        _APP.removeHandler(self)
        _APP.setLevel(self._previous_level)
        if self._listener:
            self._queue.join()
            self._listener.stop()
            self._disk.close()
            self._listener = None
        self.close()

    def file_error(self):
        record = _APP.makeRecord(
            _APP.name,
            logging.ERROR,
            __file__,
            0,
            "Не удалось записать журнал на диск. Записи доступны в окне диагностики.",
            (),
            sys.exc_info(),
        )
        assert self.lock is not None
        with self.lock:
            self._append(Entry(logging.ERROR, _redact(self.format(record))))

    def _restore(self):
        # Keep tracebacks as part of the preceding event, including after a restart.
        assert self.path is not None
        for path in (self.path.with_name(self.path.name + ".1"), self.path):
            try:
                with path.open("rb") as stream:
                    stream.seek(max(0, path.stat().st_size - _MAX_BYTES))
                    data = stream.read(_MAX_BYTES).decode("utf-8", errors="replace")
            except OSError:
                continue
            matches = list(_HEADER.finditer(data))
            for i, match in enumerate(matches):
                end = matches[i + 1].start() if i + 1 < len(matches) else len(data)
                text = data[match.start() : end].rstrip().replace("\r\n", "\n")
                self._append(Entry(logging.getLevelNamesMapping()[match[1]], _redact(text)))

    def entries(self) -> tuple[Entry, ...]:
        assert self.lock is not None
        with self.lock:
            return tuple(self._entries)

    def _append(self, entry: Entry):
        self._entries.append(entry)
        self.revision += 1
        if entry.level >= logging.ERROR:
            self.last_error = entry

    def emit(self, record: logging.LogRecord):
        # Handler.handle holds the lock. Keep only strings, never exception frames
        # (which could retain an entire clip in memory).
        try:
            text = _redact(self.format(record))
            self._append(Entry(record.levelno, text))
            if self._listener:
                message = logging.LogRecord(record.name, record.levelno, "", 0, text, (), None)
                self._queue.put_nowait(message)
        except Full:
            self._append(
                Entry(logging.WARNING, "Очередь журнала заполнена. Запись осталась в окне.")
            )
        except Exception:
            self.handleError(record)
