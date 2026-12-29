import importlib.util
import json
from unittest.mock import Mock

import pytest


spec = importlib.util.spec_from_file_location("publish", "scripts/publish_unofficialpi.py")
publisher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(publisher)
ENV = {"OCTOPI_RUN_ID": "42", "OCTOPI_RUN_ATTEMPT": "1", "OCTOPI_SHA": "octopi"}


@pytest.fixture
def artifacts(tmp_path):
    root = tmp_path / "artifacts"
    for arch in publisher.DEVICES:
        directory = root / f"octopi-publish-{arch}"
        directory.mkdir(parents=True)
        archive = directory / "test.zip"
        archive.write_bytes(arch.encode())
        publisher.write_json(directory / "provenance.json", {
            "archive": archive.name, "architecture": arch, "version": "1.2.0",
            "octopi_sha": "octopi", "custompios_sha": "b" * 40,
            "run_id": "42", "run_attempt": "1",
            "entry": {
                "image_download_sha256": publisher.digest(archive, "sha256"),
                "image_download_size": archive.stat().st_size,
            },
        })
    return root


@pytest.mark.parametrize("channel,folders", [
    ("nightly", [publisher.NIGHTLY["arm64"], publisher.NIGHTLY["armhf"]]),
    ("rc", [f"{publisher.ROOT}/rcs"] * 2),
    ("stable", [publisher.ROOT] * 2),
])
def test_prepare(channel, folders, artifacts, tmp_path):
    token, entries, feed_entries, uploads = publisher.prepare(
        channel, artifacts, tmp_path, "2026-11-29", ENV)
    assert token == "42-1"
    assert feed_entries == entries
    assert len({entry["url"] for entry in entries}) == 2
    for entry, folder in zip(entries, folders):
        assert entry["url"].startswith(f"{publisher.WEB}{folder}/")
        assert any(publisher.WEB + destination == entry["url"] for _, destination in uploads)


@pytest.mark.parametrize("bad", ["old-run", "corrupt", "mixed-source"])
def test_reject_bad_artifacts(bad, artifacts, tmp_path):
    directory = artifacts / "octopi-publish-armhf"
    manifest = directory / "provenance.json"
    data = json.loads(manifest.read_text())
    if bad == "old-run":
        data["run_attempt"] = "0"
    elif bad == "mixed-source":
        data["custompios_sha"] = "other"
    else:
        (directory / "test.zip").write_bytes(b"other")
    publisher.write_json(manifest, data)
    with pytest.raises(ValueError):
        publisher.prepare("nightly", artifacts, tmp_path, "2026-11-29", ENV)


def test_nightly_preserves_releases_and_drops_jenkins():
    def entry(path):
        return {"url": publisher.WEB + publisher.ROOT + path}

    stable = entry("/stable.zip")
    rc = entry("/rcs/rc.zip")
    bad = entry("/nightly/stale.zip")
    good = entry("/nightly/previous-gha-41-1-armhf.zip")
    older = entry("/nightly/older-gha-40-1-armhf.zip")
    new = entry("/nightly/new-gha-42-1-armhf.zip")
    previous = {"os_list": [stable, rc, bad, good, older]}
    assert publisher.update_feed(previous, "nightly", [new])["os_list"] == [stable, rc, new, good]


THREE = {"armhf": "armhf", "arm64": "arm64", "lepotato": "arm64"}


def three_target_artifacts(root):
    for target, arch in THREE.items():
        directory = root / f"octopi-publish-{target}"
        directory.mkdir(parents=True, exist_ok=True)
        suffix = "lepotato" if target == "lepotato" else "lite"
        archive = f"octopi-trixie-{arch}-{suffix}-1.2.0.zip"
        payload = target.encode()
        (directory / archive).write_bytes(payload)
        publisher.write_json(directory / "provenance.json", {
            "target": target, "architecture": arch, "archive": archive, "version": "1.2.0",
            "run_id": "42", "run_attempt": "1", "octopi_sha": "a" * 40,
            "custompios_sha": "b" * 40,
            "entry": {
                "image_download_sha256": publisher.digest(directory / archive, "sha256"),
                "image_download_size": len(payload),
            },
        })
    return root


def test_lepotato_is_published_but_stays_out_of_the_pi_feed(tmp_path):
    artifacts = three_target_artifacts(tmp_path / "artifacts")
    env = {**ENV, "OCTOPI_SHA": "a" * 40}
    _, entries, feed_entries, uploads = publisher.prepare(
        "nightly", artifacts, tmp_path, "2026-11-29", env)
    # Every archive is still verified and uploaded.
    assert len(entries) == 3
    assert any("lepotato" in destination for _, destination in uploads)
    # ...but the Raspberry Pi Imager feed only lists Raspberry Pi boards.
    assert len(feed_entries) == 2
    assert not any("lepotato" in entry["url"] for entry in feed_entries)


def test_nightly_feed_drops_existing_lepotato_entries():
    def entry(path):
        return {"url": publisher.WEB + publisher.ROOT + path}

    stable = entry("/stable.zip")
    lepotato = entry("/debian_lepotato/nightly/previous-build-abc1234-def456789012.zip")
    good = entry("/nightly/previous-gha-41-1-armhf.zip")
    previous = {"os_list": [stable, lepotato, good]}
    new = entry("/nightly/new-gha-42-1-arm64.zip")
    assert publisher.update_feed(previous, "nightly", [new])["os_list"] == [stable, new, good]


@pytest.mark.parametrize("fail", ["upload", "hash", None])
def test_feed_switch_happens_only_after_verification(fail, monkeypatch, tmp_path):
    calls = []
    archive = tmp_path / "test.zip"
    entry = {"url": "https://unofficialpi.org/test.zip"}
    feed = tmp_path / "feed.json"

    def upload(path, destination, token):
        calls.append(destination)
        if fail == "upload":
            raise OSError("upload failed")

    def verify(entry):
        calls.append(entry["url"])
        if fail == "hash":
            raise ValueError("hash mismatch")

    server = Mock(upload=upload)
    monkeypatch.setattr(publisher, "check_public", verify)
    args = (server, "42-1", [entry], [(archive, "/test.zip")], (feed, publisher.FEED))
    if fail:
        with pytest.raises((OSError, ValueError)):
            publisher.publish(*args)
        assert publisher.FEED not in calls
    else:
        publisher.publish(*args)
        assert calls == ["/test.zip", entry["url"], publisher.FEED]


def test_rehearsal_uses_scratch_and_skips_live_paths(artifacts, tmp_path):
    token, entries, _, uploads = publisher.prepare(
        "nightly", artifacts, tmp_path, "2026-11-29", ENV, rehearsal=True)
    assert token == "42-1"
    for entry in entries:
        assert entry["url"].startswith(f"{publisher.WEB}{publisher.ROOT}/octopi-ci-rehearsal/42-1/")
    destinations = [destination for _, destination in uploads]
    assert not any("/nightly" in destination for destination in destinations)
    assert all("/octopi-ci-rehearsal/42-1/" in destination for destination in destinations)


def test_lepotato_feed_keeps_one_entry_per_directory():
    def entry(path, name):
        return {"url": publisher.WEB + path, "name": name}

    nightly = entry("/debian_lepotato/nightly/old-build-a.zip", "old nightly")
    rc = entry("/rcs/old-rc.zip", "old rc")
    new_nightly = entry("/debian_lepotato/nightly/new-build-b.zip", "new nightly")
    feed = publisher.merge_lepotato_feed(
        {"os_list": [nightly, rc]}, [new_nightly])
    assert [e["name"] for e in feed["os_list"]] == ["new nightly", "old rc"]


def test_rehearsal_publish_never_writes_the_feed(monkeypatch, tmp_path):
    calls = []
    archive = tmp_path / "test.zip"
    entry = {"url": "https://unofficialpi.org/Distros/OctoPi/octopi-ci-rehearsal/42-1/test.zip"}
    server = Mock(upload=lambda path, destination, token: calls.append(destination))
    monkeypatch.setattr(publisher, "check_public", lambda entry: calls.append(entry["url"]))
    publisher.publish(server, "42-1", [entry], [(archive, "/scratch/test.zip")])
    assert calls == ["/scratch/test.zip", entry["url"]]
    assert publisher.FEED not in calls


class FakeClient:
    def __init__(self, existing):
        self.existing = set(existing)
        self.created = []

    def stat(self, path):
        if path not in self.existing:
            raise IOError(2, "No such file")

    def mkdir(self, path):
        self.created.append(path)
        self.existing.add(path)


def test_upload_creates_missing_directories(tmp_path):
    server = publisher.Sftp.__new__(publisher.Sftp)
    server.client = FakeClient({"/Distros", "/Distros/OctoPi"})
    local = tmp_path / "file.zip"
    local.write_bytes(b"x")
    server.client.put = lambda source, target: None
    server.client.posix_rename = lambda source, target: None
    server.upload(local, "/Distros/OctoPi/octopi-ci-rehearsal/42-1/file.zip", "42-1")
    assert server.client.created == ["/Distros/OctoPi/octopi-ci-rehearsal", "/Distros/OctoPi/octopi-ci-rehearsal/42-1"]
