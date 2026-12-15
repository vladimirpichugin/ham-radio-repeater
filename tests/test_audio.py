from dataclasses import replace

import numpy as np
import pytest

from repeater.audio import (
    RATE,
    SAMPLES,
    AudioConfig,
    Detector,
    VoxConfig,
    gain,
    level_db,
    render,
)


def frame(sample: int) -> bytes:
    return sample.to_bytes(2, "little", signed=True) * SAMPLES


QUIET = frame(0)
LOUD = frame(4096)
FAST = VoxConfig(attack_ms=40, release_ms=200, pre_ms=0, min_ms=100, max_seconds=5)


def feed(detector: Detector, frames: list[bytes], cos: bool | None = None) -> list[bytes]:
    return [clip for block in frames if (clip := detector.feed(block, cos)) is not None]


@pytest.mark.parametrize(
    "config, field, invalid",
    [
        (FAST, "threshold_db", "0"),
        (FAST, "pre_ms", True),
        (FAST, "min_ms", 300.0),
        (FAST, "release_ms", 199),
        (FAST, "hysteresis_db", -1),
        (FAST, "max_seconds", 181),
        (AudioConfig(), "beep", 1),
        (AudioConfig(), "speech_filter", "false"),
        (AudioConfig(), "tx_db", -25),
        (AudioConfig(), "beep_db", 0),
        (AudioConfig(), "beep_hz", 3001),
        (AudioConfig(), "beep_pause_ms", None),
    ],
)
def test_invalid_profile_values(config, field, invalid):
    with pytest.raises(ValueError):
        replace(config, **{field: invalid})


def test_bad_frame_length_does_not_change_state():
    detector = Detector(FAST)
    with pytest.raises(ValueError):
        detector.feed(LOUD[:-2])
    assert not detector.active


def test_attack_pre_roll_and_release_round_up_without_truncating_speech():
    detector = Detector(replace(FAST, attack_ms=41, release_ms=201, pre_ms=21))
    assert not feed(detector, [frame(1), frame(2), frame(3), LOUD, LOUD])
    assert detector.active and not detector.recording
    assert not feed(detector, [LOUD] * 3 + [QUIET] * 10)
    assert detector.recording
    assert detector.feed(QUIET) == frame(2) + frame(3) + LOUD * 5
    assert not detector.active
    assert not detector.recording
    assert not detector.rejected


def test_reject_impulse_and_short_speech_even_with_long_pre_roll_and_tail():
    detector = Detector(replace(FAST, pre_ms=500, min_ms=101))
    assert not feed(detector, [QUIET] * 25 + [LOUD, QUIET])
    assert detector.rejected == 1
    assert not feed(detector, [LOUD] * 5 + [QUIET] * 10)
    assert detector.rejected == 2
    assert not detector.active
    assert feed(detector, [LOUD] * 6 + [QUIET] * 10) == [LOUD * 6]


def test_hysteresis_only_after_attack_and_short_pauses_preserved():
    detector = Detector(FAST)
    intermediate = frame(500)  # −36.3 dBFS, between the two thresholds.
    assert not feed(detector, [intermediate] * 5)
    assert not detector.active
    speech = [LOUD] * 2 + [intermediate] * 12 + [QUIET] * 9 + [LOUD]
    assert feed(detector, speech + [QUIET] * 10) == [b"".join(speech)]


def test_cos_can_force_both_open_and_closed_while_meter_tracks_input():
    detector = Detector(FAST)
    assert not feed(detector, [LOUD] * 15, False)
    assert not detector.active
    assert detector.level_db == pytest.approx(-18.062, abs=0.001)
    assert not feed(detector, [QUIET] * 5, True)
    assert detector.recording
    assert feed(detector, [LOUD] * 10, False) == [QUIET * 5]


def test_limit_excludes_pre_roll_and_release_but_counts_internal_pauses():
    detector = Detector(replace(FAST, pre_ms=40))
    exact = [QUIET] * 2 + [LOUD] * 250
    assert feed(detector, exact + [QUIET] * 10) == [b"".join(exact)]
    assert not feed(detector, [LOUD] * 247 + [QUIET] * 3 + [LOUD])
    assert detector.active and not detector.recording
    assert not feed(detector, [QUIET] * 9 + [LOUD] * 1200)
    assert detector.rejected == 1
    assert not feed(detector, [QUIET] * 10)
    assert not detector.active
    assert feed(detector, [LOUD] * 6 + [QUIET] * 10) == [LOUD * 6]


def test_gain_saturates_instead_of_wrapping_and_render_does_not_repeat_rx_gain():
    assert level_db(QUIET) == level_db(b"") == -120
    assert level_db(frame(-32768)) == 0
    assert level_db(gain(LOUD, -6)) == pytest.approx(level_db(LOUD) - 6, abs=0.01)
    assert gain(LOUD + frame(-4096), 24) == frame(32767) + frame(-32768)
    assert render(LOUD, AudioConfig(rx_db=10)) == LOUD
    assert render(LOUD, AudioConfig(tx_db=-6)) == gain(LOUD, -6)


def test_roger_beep_has_exact_pause_duration_frequency_level_and_fades():
    config = AudioConfig(beep=True, beep_ms=101, beep_pause_ms=27, tx_db=6, beep_hz=1500)
    assert not render(b"", config)
    voice = gain(LOUD, config.tx_db)
    start = voice + bytes(RATE * 27 // 1000 * 2)
    output = render(LOUD, config)
    assert output.startswith(start)
    tone = np.frombuffer(output[len(start) :], "<i2")
    assert len(tone) == RATE * 101 // 1000
    assert tone[0] == tone[-1] == 0
    assert max(tone) == pytest.approx(32768 * 10 ** (-18 / 20), abs=1)
    peak = np.argmax(abs(np.fft.rfft(tone)))
    assert peak * RATE / len(tone) == pytest.approx(1500, abs=5)


@pytest.mark.parametrize("frequency", [50, 1000, 8000])
def test_speech_filter_preserves_duration_and_attenuates_outside_voice_band(frequency):
    wave = np.sin(np.arange(RATE // 4) * (2 * np.pi * frequency / RATE))
    pcm = (wave * 4096).astype("<i2").tobytes()
    result = render(pcm, AudioConfig(speech_filter=True, tx_db=-3))
    assert len(result) == len(pcm)
    change = level_db(result[1024:-1024]) - level_db(pcm[1024:-1024])
    if frequency == 1000:
        assert change == pytest.approx(-3, abs=0.1)
    else:
        assert change < -40
