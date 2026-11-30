"""Prove the production SFTP credential can write over HTTPS-served paths."""

import argparse
from datetime import datetime, timezone
from pathlib import Path
import posixpath
import re
from urllib.error import HTTPError
from urllib.request import urlopen

from publish_unofficialpi import Sftp


WEB = "https://unofficialpi.org"


def _normalized(path):
    path = posixpath.normpath(path)
    return path if path.startswith("/") else "/" + path


def allowed(path):
    path = _normalized(path)
    if not path.startswith("/Distros/") or ".." in path.split("/"):
        return False
    if re.search(r"/nightly(-arm64)?/", path) or path.startswith("/rpi-imager/"):
        return False
    return not path.lower().endswith((".zip", ".md5", ".json", ".tar.gz", ".xz", ".img"))


def target(path):
    path = _normalized(path)
    return path if path.endswith(".txt") else path + ".txt"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", help="Existing path under the web root")
    args = parser.parse_args()
    if not allowed(args.path):
        parser.error("Path must be an unpublished test path under /Distros/")
    url = target(args.path)
    body = f"octopi-ci smoke {datetime.now(timezone.utc).isoformat()}\n".encode()

    Path("smoke.txt").write_bytes(body)
    sftp = Sftp(Path("."))
    try:
        sftp.upload("smoke.txt", url, "smoke")
    finally:
        sftp.close()
    try:
        with urlopen(WEB + url, timeout=60) as response:
            assert response.read() == body
    except HTTPError as error:
        raise SystemExit(f"Uploaded, but {WEB + url} returned HTTP {error.code}")
    print(f"Verified write and public read: {WEB + url}")


if __name__ == "__main__":
    main()
