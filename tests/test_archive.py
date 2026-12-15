import os
import wave
from pathlib import Path

import pytest

from repeater.archive import Archive, ArchiveConfig

PCM = b"\x00\x80\xff\x7f" * 480


def save(archive: Archive, pcm: bytes = PCM) -> Path:
    recording = archive.save(pcm)
    assert recording is not None
    return recording


@pytest.mark.parametrize(
    "values",
    [
        {"enabled": 1},
        {"directory": None},
        {"directory": "relative"},
        {"directory": "\0"},
        {"days": True},
        {"days": 0},
        {"days": 3651},
        {"max_mb": 10.0},
        {"max_mb": 9},
        {"max_mb": 100_001},
    ],
)
def test_bad_configuration(values):
    with pytest.raises(ValueError):
        ArchiveConfig(**values)


def test_disabled_does_not_touch_disk(tmp_path):
    archive = Archive(ArchiveConfig(), tmp_path / "default")
    assert archive.save(PCM) is None
    assert archive.entries() == []
    assert not archive.directory.exists()


def test_round_trip_restart_and_manual_delete(tmp_path, monkeypatch):
    monkeypatch.setattr("repeater.archive.time.time", lambda: 1_800_000_000.0)
    target = tmp_path / "Записи"
    archive = Archive(ArchiveConfig(enabled=True, directory=str(target)), tmp_path)
    first = save(archive)
    second = save(archive, PCM * 2)
    assert first != second
    assert archive.directory == target / "DIYHamRadioRepeater"
    assert first.parent == archive.directory
    with wave.open(str(first), "rb") as wav:
        assert wav.getparams()[:4] == (1, 2, 48_000, 960)
        assert wav.readframes(960) == PCM

    reopened = Archive(ArchiveConfig(directory=str(target)), tmp_path)
    assert reopened.entries() == [second, first]
    assert reopened.read(second) == PCM * 2
    reopened.delete(first)
    assert not first.exists()
    assert archive.entries() == [second]


def test_quota_includes_wav_headers_and_retains_newest(tmp_path):
    archive = Archive(ArchiveConfig(enabled=True, max_mb=10), tmp_path)
    first = save(archive, bytes(5 * 1024**2))
    second = save(archive, bytes(5 * 1024**2))
    assert not first.exists()
    assert archive.entries() == [second]
    for invalid in (b"", b"odd", bytes(10 * 1024**2)):
        with pytest.raises(ValueError):
            archive.save(invalid)
    assert archive.entries() == [second]


def test_expiry_ignores_foreign_and_modified_files(tmp_path, monkeypatch):
    archive = Archive(ArchiveConfig(enabled=True, days=1), tmp_path)
    now = 1_800_000_000.0
    monkeypatch.setattr("repeater.archive.time.time", lambda: now)
    expired = save(archive)
    missing = save(archive)
    missing.unlink()
    changed = save(archive)
    tampered = bytes(changed.stat().st_size)
    changed.write_bytes(tampered)
    foreign = tmp_path / "RX_2020-01-01_00-00-00_000000_123456abcdef.wav"
    foreign.write_bytes(expired.read_bytes())
    for path in (changed, foreign):
        with pytest.raises(ValueError):
            archive.delete(path)
        with pytest.raises(ValueError):
            archive.read(path)
    now += 86_401
    recent = save(archive)
    assert archive.entries() == [recent]
    assert changed.read_bytes() == tampered
    assert foreign.exists()
    assert not expired.exists()


def test_reject_same_name_outside_archive(tmp_path):
    archive = Archive(ArchiveConfig(enabled=True), tmp_path / "default")
    path = save(archive)
    copy = tmp_path / path.name
    copy.write_bytes(path.read_bytes())
    with pytest.raises(ValueError):
        archive.read(copy)
    with pytest.raises(ValueError):
        archive.delete(copy)
    assert copy.exists() and path.exists()


def test_missing_or_redirected_index(tmp_path, monkeypatch):
    archive = Archive(ArchiveConfig(enabled=True), tmp_path)
    with pytest.raises(ValueError):
        archive.delete(tmp_path / "unknown.wav")
    path = save(archive)
    monkeypatch.setattr(Path, "resolve", lambda self: tmp_path / "elsewhere" / self.name)
    with pytest.raises(OSError):
        archive.delete(path)
    assert path.exists()


def test_failed_publish_leaves_no_partial_file(tmp_path, monkeypatch):
    def fail(source, target):
        assert Path(source).is_file()
        raise OSError("test")

    archive = Archive(ArchiveConfig(enabled=True), tmp_path)
    monkeypatch.setattr(os, "rename" if os.name == "nt" else "link", fail)
    with pytest.raises(OSError, match="test"):
        archive.save(PCM)
    assert archive.entries() == []
    assert list(tmp_path.iterdir()) == [tmp_path / "recordings.sqlite3"]


def test_invalid_database_keeps_files(tmp_path):
    archive = Archive(ArchiveConfig(enabled=True), tmp_path)
    index = tmp_path / "recordings.sqlite3"
    index.write_bytes(b"foreign")
    with pytest.raises(OSError, match="индекса"):
        archive.save(PCM)
    assert index.read_bytes() == b"foreign"
    assert list(tmp_path.iterdir()) == [index]
