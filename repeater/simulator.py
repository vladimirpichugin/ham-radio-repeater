"""Synthetic input and a silent output clock. No device discovery or I/O."""

from collections.abc import Callable
from threading import Event
from time import monotonic, sleep

import numpy as np

from .audio import FRAME_MS, RATE, SAMPLES, level_db


class Simulator:
    def __init__(self, use_cos: bool = False):
        self.use_cos = use_cos
        self.keyed = False
        t = np.arange(2 * RATE) / RATE
        envelope = 0.6 + 0.4 * np.sin(2 * np.pi * 3 * t)
        wave = np.sin(2 * np.pi * 580 * t) + 0.5 * np.sin(2 * np.pi * 870 * t)
        self._tone = (envelope * wave * 13000).astype("<i2").tobytes()
        self.reset_input()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.set_ptt(False)

    def set_ptt(self, active: bool):
        self.keyed = active

    def reset_input(self):
        self._next_frame = monotonic()
        self._position = -RATE  # A second of silence before the first signal.

    def read(self) -> tuple[bytes, bool | None]:
        self._next_frame += FRAME_MS / 1000
        sleep(max(0, self._next_frame - monotonic()))
        pos = self._position
        signal = 0 <= pos < len(self._tone) // 2
        data = self._tone[2 * pos : 2 * (pos + SAMPLES)] if signal else bytes(2 * SAMPLES)
        self._position = pos + SAMPLES if pos < RATE * 14 else -RATE
        return data, signal if self.use_cos else None

    def play(self, pcm: bytes, cancelled: Event, meter: Callable[[float], None]):
        # Absolute deadlines keep Windows timer rounding from accumulating per frame.
        started = monotonic()
        for i in range(0, len(pcm), 2 * SAMPLES):
            chunk = pcm[i : i + 2 * SAMPLES]
            meter(level_db(chunk))
            end = started + (i + len(chunk)) / (RATE * 2)
            if cancelled.wait(max(0, end - monotonic())):
                return
