"""Promote published OctoPi ZIPs without rebuilding or repackaging them."""

import argparse
from datetime import datetime, timezone
import errno
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
from urllib.parse import urlsplit
from urllib.request import urlopen

from build_set import BUILD_ID, VERSION, identity
from publish_unofficialpi import (
    FEED, LEPOTATO_FEED, LEPOTATO_NIGHTLY, NIGHTLY, ROOT, WEB, Sftp, check_public, digest,
    merge_lepotato_feed, write_json,
)


RC = rf"{VERSION}-rc[1-9]\d*"


def read_public(path):
    with urlopen(WEB + path, timeout=120) as response:
        return json.load(response)


def source_path(channel, source):
    if channel == "rc" and re.fullmatch(BUILD_ID, source):
        return f"{NIGHTLY['armhf']}/build-{source}.json"
    if channel == "stable" and re.fullmatch(RC, source):
        return f"{ROOT}/rcs/octopi-{source}.json"
    raise ValueError("Use a nightly build ID for RC or a versioned RC for stable")


def plan(channel, source, release, manifest, today, folder=None):
    source_path(channel, source)
    images = manifest["images"]
    build_id = identity(images)
    version = images["armhf"]["version"]
    if build_id != manifest["build_id"]:
        raise ValueError("Build ID does not match its manifest")
    folder = folder or (f"{ROOT}/rcs" if channel == "rc" else ROOT)
    if channel == "rc":
        if manifest["channel"] != "nightly" or build_id != source:
            raise ValueError("RC promotion requires the selected nightly manifest")
        if not re.fullmatch(r"rc[1-9]\d*", release or ""):
            raise ValueError("Specify a candidate number, such as rc1")
        label = f"{version}-{release}"
    else:
        if (manifest["channel"] != "rc" or manifest.get("release") != source
                or source.rsplit("-", 1)[0] != version or release):
            raise ValueError("Stable promotion requires the selected published RC")
        label = version

    output = {}
    for target, image in images.items():
        entry = image["public_entry"]
        if any(entry[key] != value for key, value in image["entry"].items()
               if key in ("image_download_sha256", "image_download_size", "extract_sha256", "extract_size")):
            raise ValueError(f"Manifest integrity metadata disagrees for {target}")
        stem = image["archive"].removesuffix(".zip")
        if channel == "rc":
            parent = LEPOTATO_NIGHTLY if target == "lepotato" else NIGHTLY[target]
            pattern = rf"{re.escape(WEB + parent)}/\d{{4}}-\d{{2}}-\d{{2}}_{re.escape(stem)}-build-{build_id}\.zip"
        else:
            pattern = re.escape(f"{WEB}{ROOT}/rcs/{stem}-{source.rsplit('-', 1)[1]}.zip")
        if not re.fullmatch(pattern, entry["url"]):
            raise ValueError(f"Unexpected source URL for {target}")
        name = f"{stem}-{release}.zip" if channel == "rc" else image["archive"]
        board = {"armhf": "", "arm64": " 64-bit", "lepotato": " for Le Potato"}[target]
        status = "RC" if channel == "rc" else "Stable"
        if target == "lepotato":
            status = f"Beta, {status}"
        output[target] = dict(image, public_entry=dict(
            entry, url=f"{WEB}{folder}/{name}", release_date=today,
            name=f"OctoPi version {label}{board} ({status})",
        ))
        output[target]["public_entry"].pop("octopi_build_run", None)
    return {
        "build_id": build_id, "channel": channel, "release": label, "date": today,
        "promoted_from": source, "images": output,
    }, f"{folder}/octopi-{label}.json"


def fetch_zip(entry, local):
    with urlopen(entry["url"], timeout=120) as response, local.open("wb") as output:
        if response.geturl() != entry["url"]:
            raise ValueError(f"Unexpected redirect: {entry['url']}")
        size = entry["image_download_size"]
        if int(response.headers["Content-Length"]) != size:
            raise ValueError(f"Unexpected download size: {entry['url']}")
        shutil.copyfileobj(response, output, length=1024 * 1024)
    if local.stat().st_size != size or digest(local, "sha256") != entry["image_download_sha256"]:
        raise ValueError(f"Source ZIP integrity check failed: {entry['url']}")


def update_feed(feed, manifest):
    # Le Potato is not a Raspberry Pi board. Its archive stays downloadable at
    # its promoted URL, but it must not appear in the Raspberry Pi Imager feed.
    entries = [image["public_entry"] for target, image in manifest["images"].items()
               if target != "lepotato"]
    channel = manifest["channel"]
    version = manifest["images"]["armhf"]["version"]

    def keep(entry):
        path = urlsplit(entry["url"]).path
        folder, _, name = path.rpartition("/")
        if channel == "rc":
            return folder not in (f"{ROOT}/rcs", LEPOTATO_NIGHTLY)
        if folder in (ROOT, LEPOTATO_NIGHTLY):
            return False
        return not (folder == f"{ROOT}/rcs"
                    and re.search(rf"-{re.escape(version)}-rc[1-9]\d*\.zip$", name))

    return dict(feed, os_list=entries + [entry for entry in feed["os_list"] if keep(entry)])


def update_lepotato_feed(feed, manifest):
    entries = [image["public_entry"] for target, image in manifest["images"].items()
               if target == "lepotato"]
    return merge_lepotato_feed(feed, entries)


def exists(server, path):
    try:
        server.client.stat(path)
    except OSError as exc:
        if exc.errno != errno.ENOENT:
            raise
        return False
    return True


def publish(server, source, promoted, marker, work, token, rehearsal):
    if not rehearsal and promoted["channel"] == "rc":
        version = promoted["images"]["armhf"]["version"]
        if exists(server, f"{ROOT}/octopi-{version}.json"):
            raise ValueError(f"OctoPi {version} is already stable")
    if exists(server, marker):
        with server.client.open(marker) as handle:
            previous = json.load(handle)
        if (previous["build_id"] != promoted["build_id"]
                or previous["promoted_from"] != promoted["promoted_from"]):
            raise ValueError("This release name already identifies a different promotion")
        promoted["date"] = previous["date"]
        for image in promoted["images"].values():
            image["public_entry"]["release_date"] = previous["date"]
    payloads = []
    for target, image in promoted["images"].items():
        entry = image["public_entry"]
        path = urlsplit(entry["url"]).path
        local = work / Path(path).name
        fetch_zip(source["images"][target]["public_entry"], local)
        md5 = local.with_suffix(".zip.md5")
        md5.write_text(f"{digest(local, 'md5')}  {local.name}\n")
        # Check all collisions before writing anything.
        if exists(server, path):
            check_public(entry)
        if exists(server, path + ".md5"):
            with server.client.open(path + ".md5", "rb") as handle:
                if handle.read() != md5.read_bytes():
                    raise ValueError(f"Existing MD5 does not match: {path}")
        payloads.append((local, md5, path, entry))

    for local, md5, path, entry in payloads:
        if not exists(server, path):
            server.upload(local, path, token)
        if not exists(server, path + ".md5"):
            server.upload(md5, path + ".md5", token)
        check_public(entry)

    marker_file = work / "release.json"
    write_json(marker_file, promoted)
    if not exists(server, marker):
        server.upload(marker_file, marker, token)
    if not rehearsal:
        feed = work / "feed.json"
        server.get_feed(feed)
        write_json(feed, update_feed(json.loads(feed.read_text()), promoted))
        server.upload(feed, FEED, token)
        lepotato_feed = work / "lepotato-feed.json"
        write_json(lepotato_feed, update_lepotato_feed(
            server.get_optional_feed(LEPOTATO_FEED), promoted))
        server.upload(lepotato_feed, LEPOTATO_FEED, token)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("channel", choices=["rc", "stable"])
    parser.add_argument("source")
    parser.add_argument("--candidate")
    parser.add_argument("--mode", choices=["preview", "rehearsal", "publish"], default="preview")
    args = parser.parse_args()
    source = read_public(source_path(args.channel, args.source))
    today = datetime.now(timezone.utc).date().isoformat()
    rehearsal = args.mode == "rehearsal"
    token = f"{os.environ.get('GITHUB_RUN_ID', '0')}-{os.environ.get('GITHUB_RUN_ATTEMPT', '1')}"
    if not re.fullmatch(r"\d+-\d+", token):
        raise ValueError("Invalid upload token")
    folder = f"{ROOT}/octopi-ci-rehearsal/{token}" if rehearsal else None
    promoted, marker = plan(args.channel, args.source, args.candidate, source, today, folder)
    print(json.dumps(promoted, indent=2))
    print(f"Release manifest: {WEB}{marker}")
    if args.mode == "preview":
        print(json.dumps(update_feed(read_public(FEED), promoted), indent=2))
        try:
            previous_lepotato = read_public(LEPOTATO_FEED)
        except OSError:
            previous_lepotato = {"os_list": []}
        print(json.dumps(update_lepotato_feed(previous_lepotato, promoted), indent=2))
        return
    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory)
        server = Sftp(work)
        try:
            publish(server, source, promoted, marker, work, token, rehearsal)
        finally:
            server.close()


if __name__ == "__main__":
    main()
