"""Windows WASAPI and USB-2-RIG adapters. Only PTT may be released cross-thread."""

import ctypes
import logging
import re
from collections import Counter, defaultdict, deque
from collections.abc import Callable
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, replace
from threading import Condition, Event, Lock
from time import monotonic

import comtypes
import numpy as np
import pyaudiowpatch as pa
import serial
from pycaw.utils import AudioUtilities
from serial import win32
from serial.tools import list_ports

from .audio import RATE, SAMPLES, level_db
from .protection import InputPending

logger = logging.getLogger(__name__)

# PKEY_DeviceInterface_FriendlyName survives renaming the Windows endpoint.
_ADAPTER_NAME = "{026E516E-B814-414B-83CD-856D6FEF4822} 2"


@dataclass(frozen=True)
class HardwareConfig:
    input_id: str = ""
    output_id: str = ""
    port: str = ""
    ptt: str = "RTS"
    ptt_inverted: bool = False
    cos: str = "VOX"
    cos_inverted: bool = False

    def __post_init__(self):
        if not all(isinstance(s, str) for s in (self.input_id, self.output_id, self.port)):
            raise ValueError("Идентификаторы устройств должны быть строками.")
        if self.port and not re.fullmatch(r"COM[1-9][0-9]*", self.port):
            raise ValueError("Некорректный COM-порт.")
        if self.ptt not in ("RTS", "DTR") or self.cos not in ("VOX", "CTS", "DCD", "DSR"):
            raise ValueError("Некорректная линия PTT или источник COS.")
        if not isinstance(self.ptt_inverted, bool) or not isinstance(self.cos_inverted, bool):
            raise ValueError("Некорректная полярность PTT или COS.")


@dataclass(frozen=True)
class _Device:
    name: str
    index: int
    rate: int
    channels: int
    adapter_name: str = ""

    @property
    def label(self) -> str:
        return f"{self.name} ({self.rate} Гц, {self.channels} кан.)"


def _match(endpoints, records, channels_key) -> dict[str, _Device]:
    # PortAudio indices can change on each initialization. Resolve Windows endpoint
    # IDs by name within a direction, only when the mapping is one-to-one.
    counts = Counter(d.FriendlyName for d in endpoints)
    candidates = defaultdict(list)
    for r in records:
        if r[channels_key] and not r["isLoopbackDevice"]:
            candidates[r["name"]].append(
                _Device(r["name"], r["index"], int(r["defaultSampleRate"]), r[channels_key])
            )
    return {
        d.id: replace(
            candidates[d.FriendlyName][0],
            adapter_name=getattr(d, "properties", {}).get(_ADAPTER_NAME) or "",
        )
        for d in endpoints
        if counts[d.FriendlyName] == 1 and len(candidates[d.FriendlyName]) == 1
    }


@contextmanager
def _audio_system():
    # Every thread that touches the endpoint enumerator needs a COM apartment.
    comtypes.CoInitialize()
    try:
        with pa.PyAudio() as audio:
            records = list(audio.get_device_info_generator_by_host_api(host_api_type=pa.paWASAPI))
            inputs = _match(AudioUtilities.GetAllDevices(1, 1), records, "maxInputChannels")
            outputs = _match(AudioUtilities.GetAllDevices(0, 1), records, "maxOutputChannels")
            logger.debug(
                "Для WASAPI доступно %d входов и %d выходов с уникальными именами.",
                len(inputs),
                len(outputs),
            )
            yield audio, inputs, outputs
    finally:
        comtypes.CoUninitialize()


def _ports() -> dict[str, str]:
    ports = {p.device: p.description or p.device for p in sorted(list_ports.comports())}
    logger.debug("Обнаружено %d COM-портов.", len(ports))
    return ports


def discover() -> tuple[dict[str, str], dict[str, str], dict[str, str]]:
    with _audio_system() as (_, inputs, outputs):
        return (
            {key: dev.label for key, dev in inputs.items()},
            {key: dev.label for key, dev in outputs.items()},
            _ports(),
        )


class _ControlPort(serial.Serial):
    # pySerial 3.5's Win32 backend ignores both API return values. An unplugged
    # adapter must never look like a successful PTT release or an inactive COS.
    def drive(self, line: str, high: bool):
        if line == "RTS":
            action = win32.SETRTS if high else win32.CLRRTS
        else:
            action = win32.SETDTR if high else win32.CLRDTR
        if not win32.EscapeCommFunction(self._port_handle, action):
            raise OSError(f"Не удалось переключить {line} на порту {self.port}.")

    def sense(self, line: str) -> bool:
        flags = win32.DWORD()
        if not win32.GetCommModemStatus(self._port_handle, ctypes.byref(flags)):
            raise OSError(f"Не удалось прочитать {line} на порту {self.port}.")
        mask = {"CTS": win32.MS_CTS_ON, "DCD": win32.MS_RLSD_ON, "DSR": win32.MS_DSR_ON}
        return bool(flags.value & mask[line])


class Radio:
    def __init__(self, config: HardwareConfig):
        self.config = config
        self._ptt_lock = Lock()
        self._port = _ControlPort(port=None, timeout=0)
        self._ready = Condition()
        self._frames: deque[bytes | None] = deque(maxlen=25)
        self._receiving = False
        self._check_at = 0.0

    def __enter__(self):
        cfg = self.config
        if not (cfg.input_id and cfg.output_id and cfg.port):
            raise ValueError("Выберите вход, выход и COM-порт.")
        with ExitStack() as stack:
            audio, inputs, outputs = stack.enter_context(_audio_system())
            if cfg.input_id not in inputs or cfg.output_id not in outputs:
                raise OSError("Аудиоустройство недоступно или имя неоднозначно.")
            if cfg.port not in _ports():
                raise OSError(f"Порт {cfg.port} недоступен.")
            source, target = inputs[cfg.input_id], outputs[cfg.output_id]
            for direction, dev in (("Вход", source), ("Выход", target)):
                if dev.rate != RATE or dev.channels not in (1, 2):
                    raise OSError(
                        f"{direction} работает на частоте {dev.rate} Гц ({dev.channels} кан.). "
                        "Требуется 48 кГц, моно или стерео."
                    )

            self._rx_channels = source.channels
            self._tx_channels = target.channels
            logger.debug("Открытие входа WASAPI (%d Гц, %d кан.).", source.rate, source.channels)
            self._rx = audio.open(
                input=True,
                input_device_index=source.index,
                format=pa.paInt16,
                rate=RATE,
                channels=source.channels,
                frames_per_buffer=SAMPLES,
                stream_callback=self._capture,
            )
            logger.debug("Открытие выхода WASAPI (%d Гц, %d кан.).", target.rate, target.channels)
            self._tx = audio.open(
                output=True,
                output_device_index=target.index,
                format=pa.paInt16,
                rate=RATE,
                channels=target.channels,
                frames_per_buffer=SAMPLES,
                start=False,
                stream_callback=self._render,
            )
            # Configure both idle levels before opening. Drivers can still glitch
            # when the OS first opens the port, so hardware testing is essential.
            self._port.port = cfg.port
            self._port.rts = cfg.ptt == "RTS" and cfg.ptt_inverted
            self._port.dtr = cfg.ptt == "DTR" and cfg.ptt_inverted
            logger.debug(
                "Открытие COM-порта. Для PTT выбрана линия %s, полярность %s.",
                cfg.ptt,
                "обратная" if cfg.ptt_inverted else "прямая",
            )
            self._port.open()
            stack.callback(self._disconnect)
            self.set_ptt(False)
            self.reset_input()
            self._resources = stack.pop_all()
        return self

    def __exit__(self, *exc):
        self._resources.close()  # Release PTT before PortAudio closes its streams.
        logger.debug("COM-порт и аудиопотоки закрыты.")

    def _disconnect(self):
        with self._ptt_lock:
            try:
                self._port.drive(self.config.ptt, self.config.ptt_inverted)
            finally:
                self._port.close()

    def _check_devices(self):
        now = monotonic()
        if now >= self._check_at:
            devices = AudioUtilities.GetDeviceEnumerator()
            for direction, key in (
                ("Вход", self.config.input_id),
                ("Выход", self.config.output_id),
            ):
                if devices.GetDevice(key).GetState() != 1:
                    raise OSError(f"{direction} WASAPI недоступен. Аудиоустройство отключено.")
            if not self._rx.is_active():
                raise OSError("Поток записи WASAPI остановлен.")
            _ = self._port.in_waiting  # ClearCommError checks USB health even in VOX mode.
            self._check_at = now + 0.5

    def set_ptt(self, active: bool):
        with self._ptt_lock:
            if not self._port.is_open:
                if active:
                    raise OSError("COM-порт закрыт.")
                return
            if active:
                with self._ready:
                    if self._frames:
                        raise InputPending
                    self._receiving = False
            self._port.drive(self.config.ptt, active != self.config.ptt_inverted)

    def reset_input(self):
        with self._ready:
            self._frames.clear()
            self._receiving = True

    def _capture(self, data, frames, times, status):
        with self._ready:
            if self._receiving:
                valid = (
                    not status
                    and frames == SAMPLES
                    and data is not None
                    and len(data) == SAMPLES * self._rx_channels * 2
                )
                self._frames.append(data if valid else None)
                self._ready.notify()
        return None, pa.paContinue

    def read(self) -> tuple[bytes, bool | None]:
        with self._ready:
            if not self._ready.wait_for(lambda: self._frames, timeout=1):
                raise OSError("Звуковой вход не отвечает.")
            if len(self._frames) == self._frames.maxlen:
                raise OSError(f"Переполнение очереди записи. Накоплено {len(self._frames)} кадров.")
            data = self._frames.popleft()
        if data is None:
            raise OSError("Потерян кадр записи WASAPI.")
        self._check_devices()
        if self._rx_channels == 2:
            samples = np.frombuffer(data, dtype="<i2").reshape(-1, 2)
            data = samples.mean(axis=1).astype("<i2").tobytes()
        cos = None
        if self.config.cos != "VOX":
            cos = self._port.sense(self.config.cos) != self.config.cos_inverted
        return data, cos

    def _render(self, data, frames, times, status):
        if self._cancelled.is_set() or status & pa.paOutputUnderflow:
            return bytes(2 * frames * self._tx_channels), pa.paAbort
        chunk = self._pcm[self._cursor : self._cursor + frames * 2]
        self._cursor += len(chunk)
        chunk = chunk.ljust(frames * 2, b"\0")
        if self._tx_channels == 2:
            chunk = np.frombuffer(chunk, dtype="<i2").repeat(2).tobytes()
        return chunk, pa.paComplete if self._cursor == len(self._pcm) else pa.paContinue

    def play(self, pcm: bytes, cancelled: Event, meter: Callable[[float], None]):
        if not pcm or cancelled.is_set():
            return
        # A long PTT lead-in may have elapsed since the last input frame.
        self._check_devices()
        self._pcm, self._cancelled, self._cursor = pcm, cancelled, 0
        completed = False
        try:
            self._tx.start_stream()
            last, changed = 0, monotonic()
            while True:
                active = self._tx.is_active()
                cursor = self._cursor
                if cursor != last:
                    meter(level_db(pcm[last:cursor]))
                    last, changed = cursor, monotonic()
                if not active:
                    completed = cursor == len(pcm)
                    if not completed and not cancelled.is_set():
                        raise OSError(
                            "Воспроизведение WASAPI прервано. "
                            f"Передано {cursor // 2} из {len(pcm) // 2} отсчётов."
                        )
                    return
                if monotonic() - changed > 1:
                    raise OSError("Звуковой выход не отвечает.")
                self._check_devices()
                if cancelled.wait(0.01):
                    return
        finally:
            # paComplete drains the last buffer. Pa_CloseStream aborts queued
            # audio on cancellation; the worker exits this session afterwards.
            if completed and not cancelled.is_set():
                self._tx.stop_stream()
            else:
                self._tx.close()
            self._pcm = b""
