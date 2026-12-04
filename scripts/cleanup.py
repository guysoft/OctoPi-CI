"""Remove superseded OctoPi artifacts from unofficialpi.org.

Only files this repository publishes are candidates: dated ``-gha-`` ZIPs and
their sidecars, plus rehearsal uploads. Anything referenced by the live feed,
and every older non-``gha`` file, is left alone.
"""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import stat
from urllib.request import urlopen

from publish_unofficialpi import FEED, NIGHTLY, ROOT, Sftp, WEB

REHEARSAL = f"{ROOT}/octopi-ci-rehearsal"
GH = re.compile(r"^(?:\d{4}-\d\d-\d\d_)?[^/]*-gha-\d+-\d+-arm(?:hf|64)\.zip(?:\.md5|\.provenance\.json)?$")


def referenced_names(feed):
    return {entry["url"].rsplit("/", 1)[-1] for entry in feed["os_list"]}


def stale(name, mtime, now, keep, age_days, rehearsal=False):
    if name in keep:
        return False
    # Rehearsal folders are pure scratch space, so age alone decides.
    if not rehearsal and not GH.fullmatch(name):
        return False
    return (now - mtime).days >= age_days


def clean_folder(client, folder, keep, now, age_days, rehearsal=False):
    removed = []
    try:
        entries = client.listdir_attr(folder)
    except IOError:
        return removed
    for entry in entries:
        if not stat.S_ISREG(entry.st_mode or 0):
            continue
        if stale(entry.filename, datetime.fromtimestamp(entry.st_mtime, timezone.utc),
                 now, keep, age_days, rehearsal):
            client.remove(f"{folder}/{entry.filename}")
            removed.append(f"{folder}/{entry.filename}")
    if rehearsal:
        try:
            client.rmdir(folder)
        except IOError:
            pass
    return removed


def rehearsal_folders(client):
    try:
        entries = client.listdir_attr(REHEARSAL)
    except IOError:
        return []
    return [f"{REHEARSAL}/{entry.filename}" for entry in entries
            if stat.S_ISDIR(entry.st_mode or 0)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gha-days", type=int, default=7)
    parser.add_argument("--rehearsal-days", type=int, default=1)
    args = parser.parse_args()
    now = datetime.now(timezone.utc)
    with urlopen(WEB + FEED, timeout=30) as response:
        keep = referenced_names(json.load(response))

    server = Sftp(Path("."))
    removed = []
    try:
        for folder in NIGHTLY.values():
            removed += clean_folder(server.client, folder, keep, now, args.gha_days)
        for folder in rehearsal_folders(server.client):
            removed += clean_folder(server.client, folder, keep, now,
                                    args.rehearsal_days, rehearsal=True)
    finally:
        server.close()
    print("\n".join(removed) or "Nothing to clean up.")


if __name__ == "__main__":
    main()
