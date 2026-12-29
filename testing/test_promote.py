from copy import deepcopy
import hashlib
import json
from pathlib import Path

import pytest

import promote
from build_set import ARCHES, identity
from publish_unofficialpi import prepare


@pytest.fixture
def nightly(tmp_path):
    artifacts = tmp_path / "artifacts"
    env = {"OCTOPI_RUN_ID": "42", "OCTOPI_RUN_ATTEMPT": "1", "OCTOPI_SHA": "a" * 40}
    for target, arch in ARCHES.items():
        folder = artifacts / f"octopi-publish-{target}"
        folder.mkdir(parents=True)
        suffix = "lepotato" if target == "lepotato" else "lite"
        archive = f"octopi-trixie-{arch}-{suffix}-1.2.0.zip"
        payload = target.encode()
        (folder / archive).write_bytes(payload)
        (folder / "provenance.json").write_text(json.dumps({
            "target": target, "architecture": arch, "archive": archive, "version": "1.2.0",
            "run_id": "42", "run_attempt": "1", "octopi_sha": "a" * 40, "custompios_sha": "b" * 40,
            "entry": {
                "image_download_sha256": hashlib.sha256(payload).hexdigest(),
                "image_download_size": len(payload),
            },
        }))
    _, entries, _, uploads = prepare("nightly", artifacts, tmp_path, "2026-12-11", env)
    assert len(entries) == 3
    assert len({entry["url"] for entry in entries}) == 3
    manifest, _ = next((local, remote) for local, remote in uploads if Path(remote).name.startswith("build-"))
    return json.loads(manifest.read_text())


def test_build_id_depends_on_payload_not_attempt(nightly):
    changed = deepcopy(nightly["images"])
    for image in changed.values():
        image["run_id"] = "100"
        image["run_attempt"] = "2"
    assert identity(changed) == nightly["build_id"]
    changed["lepotato"]["entry"]["image_download_sha256"] = "c" * 64
    assert identity(changed) != nightly["build_id"]


def test_nightly_to_rc_to_stable(nightly):
    rc, marker = promote.plan("rc", nightly["build_id"], "rc1", nightly, "2026-12-12")
    assert marker.endswith("/rcs/octopi-1.2.0-rc1.json")
    stable, marker = promote.plan("stable", "1.2.0-rc1", "", rc, "2026-12-13")
    assert marker.endswith("/OctoPi/octopi-1.2.0.json")
    assert stable["build_id"] == rc["build_id"] == nightly["build_id"]
    for target, image in nightly["images"].items():
        assert rc["images"][target]["public_entry"]["url"].endswith(image["archive"].replace(".zip", "-rc1.zip"))
        assert stable["images"][target]["public_entry"]["url"].endswith(image["archive"])
        assert stable["images"][target]["entry"] == image["entry"]
    feed = {"os_list": [image["public_entry"] for image in nightly["images"].values()]}
    with_rc = promote.update_feed(feed, rc)
    assert len(with_rc["os_list"]) == 4
    assert not any("lepotato" in entry["url"] for entry in with_rc["os_list"])
    stable_feed = promote.update_feed(with_rc, stable)
    assert len(stable_feed["os_list"]) == 4
    assert not any("/rcs/" in entry["url"] for entry in stable_feed["os_list"])


@pytest.mark.parametrize("bad", ["missing", "source_url", "id", "skip", "wrong_rc"])
def test_rejects_invalid_promotion(bad, nightly):
    if bad == "missing":
        del nightly["images"]["lepotato"]
    elif bad == "source_url":
        nightly["images"]["lepotato"]["public_entry"]["url"] = "https://example.org/archive.zip"
    elif bad == "id":
        nightly["build_id"] = "a" * 7 + "-" + "d" * 12
    with pytest.raises(ValueError):
        if bad in ("skip", "wrong_rc"):
            promote.plan("stable", "1.2.0-rc2", None, nightly, "2026-12-12")
        else:
            promote.plan("rc", nightly["build_id"], "rc1", nightly, "2026-12-12")


def test_feed_only_switches_after_all_archives_verify(nightly, tmp_path, monkeypatch):
    from unittest.mock import Mock

    rc, marker = promote.plan("rc", nightly["build_id"], "rc1", nightly, "2026-12-12")
    writes = {}
    server = Mock()
    server.upload.side_effect = lambda local, path, token: writes.update({path: local.read_bytes()})
    server.get_feed.side_effect = lambda local: local.write_text('{"os_list":[]}')
    server.get_optional_feed.side_effect = lambda path: {"os_list": []}
    monkeypatch.setattr(promote, "exists", lambda server, path: path in writes)

    def download(entry, path):
        target = next(target for target, image in nightly["images"].items()
                      if entry == image["public_entry"])
        path.write_bytes(target.encode())

    monkeypatch.setattr(promote, "fetch_zip", download)
    monkeypatch.setattr(promote, "check_public", Mock(side_effect=ValueError("bad upload")))
    with pytest.raises(ValueError):
        promote.publish(server, nightly, rc, marker, tmp_path, "99-1", False)
    assert marker not in writes and promote.FEED not in writes

    def verify(entry):
        payload = writes[entry["url"].removeprefix(promote.WEB)]
        assert hashlib.sha256(payload).hexdigest() == entry["image_download_sha256"]

    monkeypatch.setattr(promote, "check_public", verify)
    writes.clear()
    promote.publish(server, nightly, rc, marker, tmp_path, "99-2", False)
    assert list(writes)[-3:] == [marker, promote.FEED, promote.LEPOTATO_FEED]
