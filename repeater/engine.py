"""Run one half-duplex session. Only this worker may request a transmission."""

import logging
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, replace
from enum import StrEnum
from pathlib import Path
from threading import Event
from time import monotonic

from .archive import Archive
from .audio import RATE, Detector, gain, render
from .hardware import Radio
from .profiles import Profile
from .protection import PTT, Blocked, Budget, InputPending
from .simulator import Simulator

logger = logging.getLogger(__name__)


class State(StrEnum):
    OPENING = "Подключение"
    LISTEN = "Ожидание сигнала"
    RECEIVE = "Запись сообщения"
    PAUSE = "Пауза перед повтором"
    KEY = "Включение PTT"
    PLAY = "Передача"
    TAIL = "Удержание PTT"
    LOCKOUT = "Блокировка приёма"
    STOPPED = "Остановлено"
    ERROR = "Ошибка"


@dataclass(frozen=True)
class Status:
    state: State = State.OPENING
    rx_db: float = -120
    tx_db: float = -120
    detected: bool = False
    repeated: int = 0
    rejected: int = 0
    tx_seconds: float = 0
    keyed_at: float | None = None


@dataclass
class Pending:
    ready_at: float
    sound: Future[bytes]


class Session:
    def __init__(
        self,
        profile: Profile,
        budget: Budget,
        report: Callable[[str], None],
        archive_path: Path,
        *,
        simulate: bool = True,
    ):
        self.profile = profile
        self.budget = budget
        self.report = report
        self.simulate = simulate
        self.archive = Archive(profile.archive, archive_path)
        self.cancelled = Event()
        self.status = Status()
        self._saving: Future | None = None

    def stop(self):
        # The PTT watchdog observes cancellation independently of the audio thread.
        self.cancelled.set()

    def _update(self, **values):
        self.status = replace(self.status, **values)

    def _reject(self, message: str):
        self._update(rejected=self.status.rejected + 1)
        logger.debug("Повтор отменён. %s.", message)
        self.report(f"Повтор пропущен. {message}.")

    def _save(self, pcm: bytes):
        try:
            self.archive.save(pcm)
        except Exception as exc:
            logger.exception(
                "Не удалось сохранить запись длительностью %.2f с.", len(pcm) / (2 * RATE)
            )
            self.report(f"Не удалось сохранить запись в архиве. {exc}")
        else:
            logger.debug("В архиве сохранена запись длительностью %.2f с.", len(pcm) / (2 * RATE))

    def _transmit(self, radio: Radio | Simulator, pcm: bytes):
        limits = self.profile.limits
        lease = PTT(
            radio.set_ptt, self.cancelled, self.budget, limits, len(pcm) / (2 * RATE), self.report
        )
        self._update(state=State.KEY, rx_db=-120, detected=False)
        try:
            with lease:
                self._update(keyed_at=monotonic())
                if self.cancelled.wait(limits.lead_ms / 1000):
                    return
                self._update(state=State.PLAY)
                radio.play(pcm, self.cancelled, lambda db: self._update(tx_db=db))
                self._update(state=State.TAIL, tx_db=-120)
                if self.cancelled.wait(limits.tail_ms / 1000):
                    return
        finally:
            self._update(tx_seconds=self.status.tx_seconds + lease.elapsed, keyed_at=None)
        if self.cancelled.is_set():
            return
        self._update(state=State.LOCKOUT, repeated=self.status.repeated + 1)
        logger.debug(
            "После повтора длительностью %.2f с приём заблокирован на %d мс.",
            lease.elapsed,
            limits.lockout_ms,
        )
        self.report(f"Повтор завершён за {lease.elapsed:.2f} с. PTT снят.")
        if not self.cancelled.wait(limits.lockout_ms / 1000):
            radio.reset_input()

    def _listen(self, radio: Radio | Simulator, tasks: ThreadPoolExecutor):
        config = self.profile
        detector = Detector(config.vox)
        pending: Pending | None = None
        self._update(state=State.LISTEN)
        self.report("Приём включён")
        while not self.cancelled.is_set():
            frame, cos = radio.read()
            if self.cancelled.is_set():
                break
            before = detector.rejected
            clip = detector.feed(gain(frame, config.audio.rx_db), cos)
            if detector.rejected > before:
                self._update(rejected=self.status.rejected + 1)
            if pending and detector.active:
                pending.sound.cancel()
                pending = None
                self._reject("Канал снова занят")
            if clip:
                duration = len(clip) / (2 * RATE)
                logger.debug(
                    "Принято сообщение длительностью %.2f с. Пауза перед повтором %d мс.",
                    duration,
                    config.limits.pause_ms,
                )
                self.report(f"Длительность принятого сообщения с предзаписью {duration:.2f} с.")
                pending = Pending(
                    monotonic() + config.limits.pause_ms / 1000,
                    tasks.submit(render, clip, config.audio),
                )
                if config.archive.enabled and not self.simulate:
                    if self._saving is None or self._saving.done():
                        self._saving = tasks.submit(self._save, clip)
                    else:
                        logger.warning("Запись пропущена. Архив сохраняет предыдущее сообщение.")
                        self.report("Архив занят. Запись пропущена.")

            state = State.RECEIVE if detector.recording else State.LISTEN
            self._update(
                state=State.PAUSE if pending else state,
                rx_db=detector.level_db,
                detected=detector.active,
            )
            if pending and monotonic() >= pending.ready_at and pending.sound.done():
                try:
                    self._transmit(radio, pending.sound.result())
                except InputPending:
                    continue
                except Blocked as exc:
                    self._reject(str(exc))
                pending = None
                detector = Detector(config.vox)

    def run(self):
        if self.cancelled.is_set():
            logger.debug("Запуск отменён до открытия устройств.")
            self._update(state=State.STOPPED)
            return
        mode = "Симулятор" if self.simulate else "Радиостанция"
        vox = self.profile.vox
        limits = self.profile.limits
        logger.debug(
            "Режим «%s». Детектор %s, атака %d мс, закрытие через %d мс тишины, предзапись %d мс.",
            mode,
            self.profile.hardware.cos,
            vox.attack_ms,
            vox.release_ms,
            vox.pre_ms,
        )
        if self.profile.hardware.cos == "VOX":
            logger.debug(
                "Порог VOX %d dBFS, гистерезис %d дБ, усиление входа %d дБ.",
                vox.threshold_db,
                vox.hysteresis_db,
                self.profile.audio.rx_db,
            )
        else:
            logger.debug(
                "Полярность COS %s.",
                "обратная" if self.profile.hardware.cos_inverted else "прямая",
            )
        logger.debug(
            "Предел TX %d с, допустимая доля передачи %d %%. "
            "Задержки PTT до и после звука %d и %d мс.",
            limits.tot_seconds,
            limits.duty_percent,
            limits.lead_ms,
            limits.tail_ms,
        )
        try:
            device = (
                Simulator(self.profile.hardware.cos != "VOX")
                if self.simulate
                else Radio(self.profile.hardware)
            )
            # Close the radio before waiting for outstanding disk operations.
            with ThreadPoolExecutor(max_workers=2) as tasks, device as opened:
                self._listen(opened, tasks)
        except Exception as exc:
            self.stop()
            failed_state = self.status.state
            self._update(state=State.ERROR, rx_db=-120, tx_db=-120, detected=False)
            logger.exception("Сбой на этапе «%s» в режиме «%s».", failed_state, mode)
            self.report(f"Ошибка на этапе «{failed_state}». {exc}")
        else:
            self._update(state=State.STOPPED, rx_db=-120, tx_db=-120, detected=False)
            logger.debug(
                "Сеанс завершён. Повторено %d сообщений, отклонено %d. Время передачи %.2f с.",
                self.status.repeated,
                self.status.rejected,
                self.status.tx_seconds,
            )
            self.report("Сеанс остановлен")
