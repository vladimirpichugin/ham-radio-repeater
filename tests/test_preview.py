from threading import Event
from types import SimpleNamespace
from unittest.mock import MagicMock, call

import pytest

from repeater import hardware as hw
from repeater.audio import RATE, SAMPLES
from repeater.preview import play_local

ADAPTER = "{026E516E-B814-414B-83CD-856D6FEF4822} 2"
FRAME = b"\x00\x40\x00\x80" * (SAMPLES // 2)


@pytest.fixture
def speakers(monkeypatch):
    endpoints = [
        SimpleNamespace(id="radio", FriendlyName="TX", properties={ADAPTER: "USB2RIG"}),
        SimpleNamespace(id="local", FriendlyName="Динамики", properties={ADAPTER: "Realtek"}),
    ]
    records = [
        dict(
            name=device.FriendlyName,
            index=index,
            maxInputChannels=0,
            maxOutputChannels=2,
            defaultSampleRate=RATE,
            isLoopbackDevice=False,
        )
        for index, device in enumerate(endpoints, 7)
    ]
    audio = MagicMock()
    audio.__enter__.return_value = audio
    audio.get_device_info_generator_by_host_api.return_value = records
    monkeypatch.setattr(hw.pa, "PyAudio", lambda: audio)
    monkeypatch.setattr(
        hw.AudioUtilities, "GetAllDevices", lambda flow, state: [] if flow else endpoints
    )
    monkeypatch.setattr(hw, "_ControlPort", lambda **kwargs: pytest.fail("No COM in preview"))
    return SimpleNamespace(
        audio=audio, stream=audio.open.return_value, endpoints=endpoints, records=records
    )


@pytest.mark.parametrize("channels", [1, 2])
def test_routes_complete_pcm_only_to_selected_speakers(speakers, channels):
    speakers.records[1]["maxOutputChannels"] = channels
    tail = b"\x00\x20"
    play_local(FRAME + tail, "local", "radio", Event())
    speakers.audio.open.assert_called_once_with(
        output=True,
        output_device_index=8,
        format=hw.pa.paInt16,
        rate=RATE,
        frames_per_buffer=SAMPLES,
        channels=channels,
    )
    block = (b"\x00\x40" * channels + b"\x00\x80" * channels) * (SAMPLES // 2)
    assert speakers.stream.method_calls == [
        call.write(block),
        call.write(tail * channels),
        call.stop_stream(),
        call.close(),
    ]


@pytest.mark.parametrize("output,station", [("", "radio"), ("local", ""), ("radio", "radio")])
def test_explicit_and_distinct_outputs_required(speakers, output, station):
    with pytest.raises(ValueError):
        play_local(FRAME, output, station, Event())
    speakers.audio.open.assert_not_called()


@pytest.mark.parametrize("missing", [0, 1])
def test_disconnected_device_has_no_fallback(speakers, missing):
    speakers.endpoints.pop(missing)
    with pytest.raises(OSError):
        play_local(FRAME, "local", "radio", Event())
    speakers.audio.open.assert_not_called()


@pytest.mark.parametrize("source", ["index", "name", "adapter"])
def test_reject_gateway_even_when_renamed(speakers, source):
    if source == "index":
        speakers.records[1]["index"] = speakers.records[0]["index"]
    elif source == "name":
        speakers.records[1]["name"] = speakers.endpoints[1].FriendlyName = "Output (USB-2-RIG)"
    else:
        speakers.endpoints[1].properties[ADAPTER] = "2- USB Audio Device"
    with pytest.raises(ValueError, match="радиошлюза"):
        play_local(FRAME, "local", "radio", Event())
    speakers.audio.open.assert_not_called()


@pytest.mark.parametrize("rate,channels", [(44_100, 2), (RATE, 6)])
def test_unsupported_output_format(speakers, rate, channels):
    speakers.records[1].update(defaultSampleRate=rate, maxOutputChannels=channels)
    with pytest.raises(OSError, match="48 кГц"):
        play_local(FRAME, "local", "radio", Event())
    speakers.audio.open.assert_not_called()


def test_cancel_before_and_during_playback(speakers):
    cancelled = Event()
    cancelled.set()
    play_local(FRAME, "local", "radio", cancelled)
    speakers.audio.open.assert_not_called()
    cancelled.clear()
    speakers.stream.write.side_effect = lambda data: cancelled.set()
    play_local(FRAME * 3, "local", "radio", cancelled)
    speakers.stream.write.assert_called_once()
    speakers.stream.stop_stream.assert_not_called()
    speakers.stream.close.assert_called_once()


def test_cancel_during_device_discovery(speakers):
    cancelled = Event()
    speakers.audio.__enter__.side_effect = lambda: cancelled.set() or speakers.audio
    play_local(FRAME, "local", "radio", cancelled)
    speakers.audio.open.assert_not_called()
    speakers.audio.__exit__.assert_called_once()


def test_invalid_pcm_and_output_failure(speakers):
    with pytest.raises(ValueError, match="PCM16"):
        play_local(b"odd", "local", "radio", Event())
    speakers.audio.open.assert_not_called()
    speakers.stream.write.side_effect = OSError("driver")
    with pytest.raises(OSError, match="driver"):
        play_local(FRAME, "local", "radio", Event())
    speakers.stream.close.assert_called_once()
    speakers.audio.__exit__.assert_called_once()
