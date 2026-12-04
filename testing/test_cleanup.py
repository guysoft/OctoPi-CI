"""Tests for artifact cleanup rules."""

from datetime import datetime, timedelta, timezone
import stat

import cleanup

NOW = datetime(2026, 12, 3, tzinfo=timezone.utc)
OLD = NOW - timedelta(days=10)
NEW = NOW - timedelta(hours=2)
KEEP = {"2026-12-03_octopi-gha-1-1-armhf.zip"}


def test_keeps_files_referenced_by_the_feed():
    name = "2026-12-03_octopi-gha-1-1-armhf.zip"
    assert not cleanup.stale(name, OLD, NOW, {name}, 7)


def test_removes_old_unreferenced_gha_files():
    for name in [
        "2026-11-01_octopi-gha-9-1-armhf.zip",
        "2026-11-01_octopi-gha-9-1-arm64.zip.md5",
        "2026-11-01_octopi-gha-9-1-arm64.zip.provenance.json",
    ]:
        assert cleanup.stale(name, OLD, NOW, KEEP, 7)


def test_keeps_recent_and_foreign_files():
    assert not cleanup.stale("2026-12-03_octopi-gha-2-1-armhf.zip", NEW, NOW, KEEP, 7)
    assert not cleanup.stale("2025-10-01_2025-05-13-octopi-bookworm-armhf-lite-1.2.0.zip", OLD, NOW, KEEP, 7)
    assert not cleanup.stale("2025-10-01_ffmpeg-hls-arm.tar.gz", OLD, NOW, KEEP, 7)
    assert not cleanup.stale("2026-12-03_rpi-imager-snipplet.json", OLD, NOW, KEEP, 7)


def test_rehearsal_removes_any_stale_file():
    for name in ["2026-11-30_arm64_rpi-imager-snipplet.json", "2026-11-30_ffmpeg-hls-arm.tar.gz"]:
        assert cleanup.stale(name, OLD, NOW, KEEP, 1, rehearsal=True)
        assert not cleanup.stale(name, NEW, NOW, KEEP, 1, rehearsal=True)
    assert not cleanup.stale("listed.zip", OLD, NOW, {"listed.zip"}, 1, rehearsal=True)


class FakeEntry:
    def __init__(self, name, mtime, is_dir=False):
        self.filename = name
        self.st_mtime = mtime.timestamp()
        self.st_mode = stat.S_IFDIR if is_dir else stat.S_IFREG


class FakeClient:
    def __init__(self, entries):
        self.entries = entries
        self.removed = []

    def listdir_attr(self, folder):
        return self.entries.get(folder, [])

    def remove(self, path):
        self.removed.append(path)

    def rmdir(self, path):
        self.removed.append(path + "/")


def test_clean_folder_removes_only_stale_files():
    client = FakeClient({
        "/nightly": [
            FakeEntry("2026-11-01_octopi-gha-9-1-armhf.zip", OLD),
            FakeEntry("2026-12-03_octopi-gha-1-1-armhf.zip", OLD),
            FakeEntry("2026-12-02_octopi-gha-2-1-armhf.zip", NEW),
            FakeEntry("subdir", OLD, is_dir=True),
        ]
    })
    removed = cleanup.clean_folder(client, "/nightly", KEEP, NOW, 7)
    assert removed == ["/nightly/2026-11-01_octopi-gha-9-1-armhf.zip"]
    assert client.removed == removed


def test_rehearsal_folders_lists_directories_only():
    client = FakeClient({
        cleanup.REHEARSAL: [
            FakeEntry("46375315924-1", OLD, is_dir=True),
            FakeEntry("stray.zip", OLD),
        ]
    })
    assert cleanup.rehearsal_folders(client) == [f"{cleanup.REHEARSAL}/46375315924-1"]


def test_clean_folder_empties_rehearsal_directory():
    client = FakeClient({
        "/rehearsal/42-1": [
            FakeEntry("2026-11-30_arm64_rpi-imager-snipplet.json", OLD),
            FakeEntry("2026-11-30_ffmpeg-hls-arm.tar.gz", OLD),
        ]
    })
    removed = cleanup.clean_folder(client, "/rehearsal/42-1", set(), NOW, 1, rehearsal=True)
    assert len(removed) == 2
    assert client.removed[-1] == "/rehearsal/42-1/"
