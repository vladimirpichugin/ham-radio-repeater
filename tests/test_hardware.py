"""Fake the OS interfaces, including port open. No audio or PTT reaches real devices."""

import ctypes
import logging
from dataclasses import replace
from threading import Event, Thread
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from repeater import hardware as hw
from repeater.audio import SAMPLES

CONFIG = hw.HardwareConfig(input_id="mic", output_id="speaker", port="COM8")
FRAME = b"\x00\x40" * SAMPLES


@pytest.mark.parametrize(
    "values",
    [
        {"input_id": None},
        {"output_id": 1},
        {"port": "LPT1"},
        {"ptt": "CTS"},
        {"cos": "RTS"},
        {"ptt_inverted": 1},
        {"cos_inverted": "false"},
    ],
)
def test_invalid_profile(values):
    with pytest.raises(ValueError):
        hw.HardwareConfig(**values)


@pytest.fixture
def rig(monkeypatch):
    rig = SimpleNamespace(
        endpoints=[
            [SimpleNamespace(id="speaker", FriendlyName="TX")],
            [SimpleNamespace(id="mic", FriendlyName="RX")],
        ],
        records=[
            dict(
                index=2,
                name="TX",
                maxInputChannels=0,
                maxOutputChannels=2,
                defaultSampleRate=48000,
                isLoopbackDevice=False,
            ),
            dict(
                index=4,
                name="RX",
                maxInputChannels=2,
                maxOutputChannels=0,
                defaultSampleRate=48000,
                isLoopbackDevice=False,
            ),
            dict(
                index=5,
                name="RX",
                maxInputChannels=2,
                maxOutputChannels=0,
                defaultSampleRate=48000,
                isLoopbackDevice=True,
            ),
        ],
        events=[],
        flags=0,
        healthy=True,
        blocks=[],
        output_flags=0,
        audio=MagicMock(),
        rx=MagicMock(),
        tx=MagicMock(),
        devices=MagicMock(),
    )
    rig.audio.__enter__.return_value = rig.audio
    rig.audio.get_device_info_generator_by_host_api.return_value = rig.records
    rig.audio.open.side_effect = [rig.rx, rig.tx]
    rig.devices.GetDevice.return_value.GetState.return_value = 1
    monkeypatch.setattr(hw.pa, "PyAudio", lambda: rig.audio)
    monkeypatch.setattr(hw.AudioUtilities, "GetAllDevices", lambda flow, state: rig.endpoints[flow])
    monkeypatch.setattr(hw.AudioUtilities, "GetDeviceEnumerator", lambda: rig.devices)
    monkeypatch.setattr(
        hw.list_ports,
        "comports",
        lambda: [SimpleNamespace(device="COM8", description="USB (COM8)")],
    )

    def open_port(port):
        rig.events.append(("open", port.port, port.rts, port.dtr))
        port.is_open = True

    def close_port(port):
        # IOBase can call close() again during a later test's garbage collection.
        if port.is_open:
            rig.events.append("close")
            port.is_open = False

    def drive(handle, action):
        rig.events.append(action)
        return rig.healthy

    def status(handle, flags):
        ctypes.cast(flags, hw.win32.LPDWORD).contents.value = rig.flags
        return rig.healthy

    monkeypatch.setattr(hw._ControlPort, "open", open_port)
    monkeypatch.setattr(hw._ControlPort, "close", close_port)
    monkeypatch.setattr(hw._ControlPort, "in_waiting", 0)
    monkeypatch.setattr(hw.win32, "EscapeCommFunction", drive)
    monkeypatch.setattr(hw.win32, "GetCommModemStatus", status)

    def capture(data, status=0):
        callback = rig.audio.open.call_args_list[0].kwargs["stream_callback"]
        callback(data, SAMPLES, {}, status)

    def play_block():
        callback = rig.audio.open.call_args_list[1].kwargs["stream_callback"]
        block, result = callback(None, SAMPLES, {}, rig.output_flags)
        rig.blocks.append(block)
        return result == hw.pa.paContinue

    rig.capture = capture
    rig.tx.is_active.side_effect = play_block
    return rig


def test_discovery_ignores_loopback_and_ambiguous_names(rig):
    inputs, outputs, ports = hw.discover()
    assert set(inputs) == {"mic"}
    assert set(outputs) == {"speaker"}
    assert ports == {"COM8": "USB (COM8)"}
    rig.endpoints[0].append(SimpleNamespace(id="other", FriendlyName="TX"))
    rig.records.append(dict(rig.records[1], index=8))
    assert hw.discover() == ({}, {}, ports)
    assert not rig.events


def test_debug_hardware_logs_formats_but_not_device_ids_or_audio(rig, caplog):
    config = replace(CONFIG, input_id="private-id", output_id="second-private-id")
    rig.endpoints[0][0].id = config.output_id
    rig.endpoints[1][0].id = config.input_id
    caplog.set_level(logging.DEBUG, logger=hw.__name__)
    with hw.Radio(config) as radio:
        before = len(caplog.records)
        for _ in range(50):
            rig.capture(FRAME * 2)
            radio.read()
        radio.set_ptt(True)
        radio.play(FRAME, Event(), lambda db: None)
        radio.set_ptt(False)
        assert len(caplog.records) == before
    assert "48000 Гц" in caplog.text and "RTS" in caplog.text
    assert "private-id" not in caplog.text
    assert "·" not in caplog.text


@pytest.mark.parametrize("changes", [{"input_id": "lost"}, {"output_id": "lost"}, {"port": "COM9"}])
def test_missing_device_never_falls_back(rig, changes):
    with pytest.raises(OSError), hw.Radio(replace(CONFIG, **changes)):
        pytest.fail()
    assert not rig.audio.open.called
    assert not rig.events


def test_unsupported_format_before_port_open(rig):
    rig.records[1]["defaultSampleRate"] = 44100
    with pytest.raises(OSError, match="48 кГц"), hw.Radio(CONFIG):
        pytest.fail()
    assert not rig.events


def test_input_opened_before_output_failure_is_cleaned_up(rig):
    rig.audio.open.side_effect = [rig.rx, OSError("no output")]
    with pytest.raises(OSError, match="no output"), hw.Radio(CONFIG):
        pytest.fail()
    rig.audio.__exit__.assert_called_once()
    assert not rig.events


def test_inverted_ptt_released_from_watchdog_and_on_failure(rig):
    config = replace(CONFIG, ptt="DTR", ptt_inverted=True)
    with pytest.raises(RuntimeError), hw.Radio(config) as radio:
        radio.set_ptt(True)
        watchdog = Thread(target=radio.set_ptt, args=(False,))
        watchdog.start()
        watchdog.join(timeout=1)
        assert not watchdog.is_alive()
        radio.set_ptt(True)
        raise RuntimeError()
    assert rig.events == [
        ("open", "COM8", False, True),
        hw.win32.SETDTR,
        hw.win32.CLRDTR,
        hw.win32.SETDTR,
        hw.win32.CLRDTR,
        hw.win32.SETDTR,
        "close",
    ]
    radio.set_ptt(False)
    with pytest.raises(OSError):
        radio.set_ptt(True)


def test_ptt_failure_still_closes_port(rig):
    rig.healthy = False
    with pytest.raises(OSError, match="RTS"), hw.Radio(CONFIG):
        pytest.fail()
    assert rig.events[-1] == "close"
    rig.audio.__exit__.assert_called_once()


@pytest.mark.parametrize(
    "line,mask",
    [
        ("CTS", hw.win32.MS_CTS_ON),
        ("DSR", hw.win32.MS_DSR_ON),
        ("DCD", hw.win32.MS_RLSD_ON),
    ],
)
def test_cos_and_mono_input(rig, line, mask):
    rig.records[1]["maxInputChannels"] = 1
    with hw.Radio(replace(CONFIG, cos=line, cos_inverted=True)) as radio:
        rig.capture(FRAME)
        assert radio.read() == (FRAME, True)
        rig.flags = mask
        rig.capture(FRAME)
        assert radio.read() == (FRAME, False)
        rig.healthy = False
        rig.capture(FRAME)
        with pytest.raises(OSError, match=line):
            radio.read()
        rig.healthy = True


def test_stereo_playback_and_rx_lockout(rig):
    with hw.Radio(CONFIG) as radio:
        assert rig.audio.open.call_args_list[0].kwargs["input_device_index"] == 4
        assert rig.audio.open.call_args_list[1].kwargs["output_device_index"] == 2
        rig.capture(FRAME * 2)
        with pytest.raises(hw.InputPending):
            radio.set_ptt(True)
        assert hw.win32.SETRTS not in rig.events
        assert radio.read() == (FRAME, None)
        radio.set_ptt(True)
        for _ in range(50):
            rig.capture(FRAME * 2)
        meter = []
        radio.play(FRAME + b"\x01\x00", Event(), meter.append)
        assert rig.blocks == [FRAME * 2, (b"\x01\x00" * 2).ljust(SAMPLES * 4, b"\0")]
        assert meter[0] == pytest.approx(-6.02, abs=0.01)
        rig.tx.stop_stream.assert_called_once()
        radio.set_ptt(False)
        radio.reset_input()
        rig.capture(b"\x00\x40\x00\x00" * SAMPLES)
        assert radio.read() == (b"\x00\x20" * SAMPLES, None)


def test_cancel_aborts_instead_of_draining_queued_audio(rig):
    rig.records[0]["maxOutputChannels"] = 1
    with hw.Radio(CONFIG) as radio:
        stop = Event()
        radio.set_ptt(True)
        radio.play(FRAME * 3, stop, lambda level: stop.set())
        rig.tx.close.assert_called_once()
        assert rig.blocks == [FRAME]
    assert rig.events[-3:] == [hw.win32.SETRTS, hw.win32.CLRRTS, "close"]


def test_input_loss_and_inactive_endpoint(rig):
    with hw.Radio(CONFIG) as radio:
        rig.capture(FRAME * 2, status=hw.pa.paInputOverflow)
        with pytest.raises(OSError, match="кадр"):
            radio.read()
        rig.devices.GetDevice.return_value.GetState.return_value = 0
        rig.capture(FRAME * 2)
        with pytest.raises(OSError, match="отключено"):
            radio.read()


def test_stale_input_backlog_is_not_replayed(rig):
    with hw.Radio(CONFIG) as radio:
        for _ in range(50):
            rig.capture(FRAME * 2)
        with pytest.raises(OSError, match="Переполнение"):
            radio.read()


def test_output_underflow_aborts_and_releases_ptt(rig):
    rig.output_flags = hw.pa.paOutputUnderflow
    with pytest.raises(OSError, match="прервано"), hw.Radio(CONFIG) as radio:
        radio.set_ptt(True)
        radio.play(FRAME, Event(), lambda level: pytest.fail())
    assert rig.blocks == [bytes(SAMPLES * 4)]
    rig.tx.close.assert_called_once()
    assert rig.events[-2:] == [hw.win32.CLRRTS, "close"]
