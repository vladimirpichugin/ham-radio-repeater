"""Blocking local preview of mono PCM16, independent of the radio and its COM port."""

import re
from contextlib import closing
from threading import Event

import numpy as np
import pyaudiowpatch as pa

from .audio import RATE, SAMPLES
from .hardware import _audio_system


def _gateway(label: str) -> bool:
    # Windows allows renaming speakers, so check the adapter name separately.
    compact = re.sub(r"[\W_]+", "", label.casefold())
    return "usb2rig" in compact or "usbaudiodevice" in compact


def play_local(pcm: bytes, output_id: str, station_id: str, cancelled: Event) -> None:
    if cancelled.is_set():
        return
    if not output_id or not station_id or output_id == station_id:
        raise ValueError("Выберите отдельные выходы для станции и прослушивания.")
    if not pcm or len(pcm) % 2:
        raise ValueError("Ожидается непустая запись в формате PCM16.")

    with _audio_system() as (audio, _, outputs):
        if station_id not in outputs or output_id not in outputs:
            raise OSError("Выход станции или динамики недоступны либо имя неоднозначно.")
        target = outputs[output_id]
        if (
            target.index == outputs[station_id].index
            or _gateway(target.name)
            or _gateway(target.adapter_name)
        ):
            raise ValueError("Выход радиошлюза нельзя использовать для прослушивания.")
        if target.rate != RATE or target.channels not in (1, 2):
            raise OSError(f"Для прослушивания требуется 48 кГц, моно или стерео. {target.label}")
        if cancelled.is_set():
            return

        stream = audio.open(
            output=True,
            output_device_index=target.index,
            format=pa.paInt16,
            rate=RATE,
            channels=target.channels,
            frames_per_buffer=SAMPLES,
        )
        with closing(stream):
            for offset in range(0, len(pcm), SAMPLES * 2):
                if cancelled.is_set():
                    return
                chunk = pcm[offset : offset + SAMPLES * 2]
                if target.channels == 2:
                    chunk = np.frombuffer(chunk, dtype="<i2").repeat(2).tobytes()
                stream.write(chunk)
            # Drain the final buffer only on success. Close directly on cancellation.
            if not cancelled.is_set():
                stream.stop_stream()
