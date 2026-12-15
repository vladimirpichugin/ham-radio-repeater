"""Mono PCM16 audio. Durations in the detector are measured in received frames."""

from collections import deque
from dataclasses import dataclass
from math import ceil, log10

import numpy as np

RATE = 48_000
FRAME_MS = 20
SAMPLES = RATE * FRAME_MS // 1000
_PCM = np.dtype("<i2")
_FLOOR_DB = -120.0


def _integer(name: str, value: int, low: int, high: int) -> None:
    # bool is a subclass of int, but JSON true/false are never valid durations.
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"Для параметра „{name}“ укажите целое число от {low} до {high}.")


@dataclass(frozen=True)
class VoxConfig:
    threshold_db: int = -35
    attack_ms: int = 80
    release_ms: int = 1200
    pre_ms: int = 300
    min_ms: int = 300
    max_seconds: int = 30
    hysteresis_db: int = 3

    def __post_init__(self) -> None:
        _integer("Порог VOX", self.threshold_db, -60, -10)
        _integer("Атака VOX", self.attack_ms, 20, 500)
        _integer("Задержка закрытия", self.release_ms, 200, 5000)
        _integer("Предварительный буфер", self.pre_ms, 0, 2000)
        _integer("Минимальная запись", self.min_ms, 100, 2000)
        _integer("Максимальная запись", self.max_seconds, 5, 180)
        _integer("Гистерезис", self.hysteresis_db, 0, 12)


@dataclass(frozen=True)
class AudioConfig:
    rx_db: int = 0
    tx_db: int = 0
    beep: bool = False
    beep_hz: int = 1000
    beep_ms: int = 100
    beep_db: int = -18
    beep_pause_ms: int = 100
    speech_filter: bool = False

    def __post_init__(self) -> None:
        _integer("Усиление RX", self.rx_db, -24, 24)
        _integer("Усиление TX", self.tx_db, -24, 24)
        _integer("Частота тона", self.beep_hz, 300, 3000)
        _integer("Длительность тона", self.beep_ms, 20, 2000)
        _integer("Уровень тона", self.beep_db, -60, -3)
        _integer("Пауза перед тоном", self.beep_pause_ms, 0, 2000)
        if type(self.beep) is not bool or type(self.speech_filter) is not bool:
            raise ValueError("Для тона и речевого фильтра ожидаются значения true или false")


def level_db(pcm: bytes) -> float:
    """RMS in dBFS with a finite floor suitable for UI meters."""
    if not pcm:
        return _FLOOR_DB
    samples = np.frombuffer(pcm, _PCM).astype(np.float32)
    power = float(np.mean(samples * samples)) / 32768**2
    return max(_FLOOR_DB, 10 * log10(power)) if power else _FLOOR_DB


def _encode(samples: np.ndarray) -> bytes:
    # Reuse the private float buffer for long clips (up to 180 seconds).
    np.rint(samples, out=samples)
    np.clip(samples, -32768, 32767, out=samples)
    return samples.astype(_PCM).tobytes()


def gain(frame: bytes, db: int) -> bytes:
    if db == 0:
        return frame
    samples = np.frombuffer(frame, _PCM).astype(np.float32)
    samples *= 10 ** (db / 20)
    return _encode(samples)


class Detector:
    """A session starts with consecutive open frames and ends after quiet frames.

    Supply the logical COS level instead of None to bypass level gating. The
    pre-roll stays separate so neither it nor the release tail counts as speech.
    """

    def __init__(self, config: VoxConfig):
        self.config = config
        self._attack = ceil(config.attack_ms / FRAME_MS)
        self._release = ceil(config.release_ms / FRAME_MS)
        self._minimum = ceil(config.min_ms / FRAME_MS)
        self._maximum = config.max_seconds * 1000 // FRAME_MS
        self._pre: deque[bytes] = deque(maxlen=ceil(config.pre_ms / FRAME_MS))
        self._message: list[bytes] = []
        self._quiet = 0
        self._blocked = False
        self.level_db = _FLOOR_DB
        self.rejected = 0

    @property
    def active(self) -> bool:
        return bool(self._message) or self._blocked

    @property
    def recording(self) -> bool:
        return len(self._message) >= self._attack

    def feed(self, frame: bytes, cos: bool | None = None) -> bytes | None:
        if len(frame) != SAMPLES * _PCM.itemsize:
            raise ValueError(f"Ожидается кадр PCM16 из {SAMPLES} отсчётов")
        self.level_db = level_db(frame)
        threshold = self.config.threshold_db
        if self.recording or self._blocked:
            threshold -= self.config.hysteresis_db
        signal = self.level_db >= threshold if cos is None else cos

        if self._blocked:
            # Never split an overlong transmission into a new message.
            self._quiet = 0 if signal else self._quiet + 1
            if self._quiet == self._release:
                self._quiet = 0
                self._blocked = False
            return None

        if signal:
            self._quiet = 0
            if len(self._message) >= self._maximum:
                self._blocked = True
                self._message.clear()
                self._pre.clear()
                self.rejected += 1
            else:
                self._message.append(frame)
            return None

        if not self.recording:
            if self._message:
                self.rejected += 1
                self._pre.extend(self._message)
                self._message.clear()
            self._pre.append(frame)
            return None

        self._quiet += 1
        self._message.append(frame)
        if self._quiet < self._release:
            return None

        del self._message[-self._quiet :]
        self._quiet = 0
        result = None
        if len(self._message) >= self._minimum:
            result = b"".join([*self._pre, *self._message])
        else:
            self.rejected += 1
        self._message.clear()
        self._pre.clear()
        return result


def _filter(pcm: bytes, db: int) -> bytes:
    # Windowed-sinc bandpass, symmetric about the current sample. Keep the
    # original duration even for clips shorter than the FIR impulse response.
    offsets = np.arange(-255, 256)
    low, high = 2 * 300 / RATE, 2 * 3400 / RATE
    band = high * np.sinc(high * offsets) - low * np.sinc(low * offsets)
    taps = (band * np.hanning(offsets.size) * 10 ** (db / 20)).astype(np.float32)
    samples = np.frombuffer(pcm, _PCM).astype(np.float32)
    filtered = np.convolve(samples, taps, mode="full")
    start = len(taps) // 2
    return _encode(filtered[start : start + len(samples)])


def _beep(config: AudioConfig) -> bytes:
    count = RATE * config.beep_ms // 1000
    tone = np.sin(np.arange(count) * (2 * np.pi * config.beep_hz / RATE))
    # Five-millisecond fades at both ends avoid clicks at arbitrary frequencies.
    fade = np.linspace(0, 1, RATE * 5 // 1000)
    tone[: len(fade)] *= fade
    tone[-len(fade) :] *= fade[::-1]
    return _encode(tone * (32768 * 10 ** (config.beep_db / 20)))


def render(pcm: bytes, config: AudioConfig) -> bytes:
    """Process a complete RX clip for TX. The tone has its own output level."""
    if not pcm:
        return b""
    speech = _filter(pcm, config.tx_db) if config.speech_filter else gain(pcm, config.tx_db)
    if not config.beep:
        return speech
    pause = bytes(RATE * config.beep_pause_ms // 1000 * _PCM.itemsize)
    return b"".join((speech, pause, _beep(config)))
