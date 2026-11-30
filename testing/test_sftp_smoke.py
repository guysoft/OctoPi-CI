"""Validate SFTP smoke-test path handling without touching a server."""

from pathlib import Path

import pytest

import importlib.util

spec = importlib.util.spec_from_file_location("smoke", Path(__file__).resolve().parents[1] / "scripts/sftp-smoke.py")
smoke = importlib.util.module_from_spec(spec)
spec.loader.exec_module(smoke)


@pytest.mark.parametrize("path", ["/Distros/OctoPi/test.txt", "/Distros/OctoPi/test"])
def test_accepts_octopi_test_paths(path):
    assert smoke.allowed(path)


@pytest.mark.parametrize("path", [
    "/etc/passwd", "/Distros/../etc/passwd", "/Distros/OctoPi/nightly/x.zip",
    "/Distros/OctoPi/nightly-arm64/x.zip", "/rpi-imager/rpi-imager-octopi.json",
])
def test_rejects_unsafe_paths(path):
    assert not smoke.allowed(path)


def test_txt_suffix_is_added():
    assert smoke.target("/Distros/OctoPi/test") == "/Distros/OctoPi/test.txt"
    assert smoke.target("/Distros/OctoPi/test.txt") == "/Distros/OctoPi/test.txt"
