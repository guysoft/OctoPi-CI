"""Publish verified artifacts from a selected OctoPi workflow run."""

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
from urllib.parse import urlsplit
from urllib.request import urlopen

from build_set import ARCHES, BUILD_ID, identity
from select_run import is_published


WEB = "https://unofficialpi.org"
ROOT = "/Distros/OctoPi"
FEED = "/rpi-imager/rpi-imager-octopi.json"
NIGHTLY = {"armhf": f"{ROOT}/nightly", "arm64": f"{ROOT}/nightly-arm64"}
LEPOTATO_NIGHTLY = f"{ROOT}/debian_lepotato/nightly"
# Le Potato is not a Raspberry Pi board, so it is listed only in this feed,
# which guysoft/pi-imager-web serves under "Unofficial".
LEPOTATO_FEED = "/rpi-imager/rpi-imager-octopi-lepotato.json"
DEVICES = {
    "arm64": ["pi3-64bit", "pi4-64bit", "pi5-64bit"],
    "armhf": ["pi1-32bit", "pi2-32bit", "pi3-32bit", "pi3-64bit",
              "pi4-32bit", "pi5-32bit", "pi5-64bit"],
}


def digest(path, algorithm):
    with path.open("rb") as file:
        return hashlib.file_digest(file, algorithm).hexdigest()


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2) + "\n")


class Sftp:
    def __init__(self, work):
        import paramiko

        password = os.environ.get("UNOFFICIALPI_SFTP_PASSWORD")
        private_key = os.environ.get("UNOFFICIALPI_SFTP_KEY")
        if bool(password) == bool(private_key):
            raise ValueError("Configure exactly one SFTP credential: password or private key")
        credentials = {"password": password}
        if private_key:
            key = work / "key"
            key.touch(mode=0o600)
            key.write_text(private_key.strip() + "\n")
            credentials = {"key_filename": str(key)}
        known = work / "known_hosts"
        known.write_text(os.environ["UNOFFICIALPI_SFTP_KNOWN_HOSTS"].strip() + "\n")
        self.ssh = paramiko.SSHClient()
        self.ssh.load_host_keys(str(known))
        self.ssh.set_missing_host_key_policy(paramiko.RejectPolicy())
        self.ssh.connect(
            os.environ["UNOFFICIALPI_SFTP_HOST"], username=os.environ["UNOFFICIALPI_SFTP_USER"],
            timeout=30, banner_timeout=30, auth_timeout=30, allow_agent=False,
            look_for_keys=False, **credentials,
        )
        self.ssh.get_transport().set_keepalive(30)
        self.client = self.ssh.open_sftp()
        self.client.get_channel().settimeout(120)

    def close(self):
        self.ssh.close()

    def ensure_dir(self, path):
        current = ""
        for part in [p for p in path.split("/") if p]:
            current += "/" + part
            try:
                self.client.stat(current)
            except IOError:
                self.client.mkdir(current)

    def get_feed(self, path):
        self.client.get(FEED, str(path))
        return json.loads(path.read_text())

    def get_optional_feed(self, path):
        try:
            with self.client.open(path) as handle:
                return json.load(handle)
        except IOError:
            return {"os_list": []}

    def upload(self, path, destination, token):
        # Stage in the destination directory so the final rename is atomic.
        folder, name = destination.rsplit("/", 1)
        self.ensure_dir(folder)
        temporary = f"{folder}/.{name}.{token}.tmp"
        self.client.put(str(path), temporary)
        self.client.posix_rename(temporary, destination)


def check_public(entry):
    with urlopen(entry["url"], timeout=120) as response:
        if response.status != 200 or response.geturl() != entry["url"]:
            raise ValueError(f"Unexpected response for {entry['url']}")
        if int(response.headers["Content-Length"]) != entry["image_download_size"]:
            raise ValueError(f"Public size mismatch for {entry['url']}")
        if hashlib.file_digest(response, "sha256").hexdigest() != entry["image_download_sha256"]:
            raise ValueError(f"Public checksum mismatch for {entry['url']}")


def prepare(channel, artifacts, work, today, env, rehearsal=False):
    # entries verify every published archive; feed_entries is what the Raspberry
    # Pi Imager feed lists. Le Potato is a non-Raspberry Pi board, so it is
    # published under debian_lepotato/ but never added to the Pi feed.
    entries, feed_entries, uploads = [], [], []
    token = f"{env['OCTOPI_RUN_ID']}-{env['OCTOPI_RUN_ATTEMPT']}"
    if not re.fullmatch(r"\d+-\d+", token):
        raise ValueError("Invalid workflow run ID")
    # Keep publishing existing two-image nightlies during the builder cutover,
    # but only a complete, versioned build can be promoted.
    first = json.loads((artifacts / "octopi-publish-armhf/provenance.json").read_text())
    images = {}
    if "target" in first:
        for target in ARCHES:
            source = artifacts / f"octopi-publish-{target}" / "provenance.json"
            images[target] = json.loads(source.read_text())
        build_id = identity(images)
    else:
        build_id = None
    custompios = None
    version = None
    for target in (*DEVICES, "lepotato") if build_id else DEVICES:
        arch = ARCHES[target]
        devices = ["aml-s905x-cc"] if target == "lepotato" else DEVICES[target]
        source = artifacts / f"octopi-publish-{target}"
        manifest = json.loads((source / "provenance.json").read_text())
        if (manifest["architecture"] != arch or manifest["octopi_sha"] != env["OCTOPI_SHA"]
                or manifest["run_id"] != env["OCTOPI_RUN_ID"]
                or manifest["run_attempt"] != env["OCTOPI_RUN_ATTEMPT"]):
            raise ValueError(f"{arch} artifact does not belong to this build attempt")
        if custompios is not None and manifest["custompios_sha"] != custompios:
            raise ValueError("The artifacts used different CustomPiOS commits")
        custompios = manifest["custompios_sha"]
        if version is not None and manifest["version"] != version:
            raise ValueError("The artifacts used different OctoPi versions")
        version = manifest["version"]

        archive_name = manifest["archive"]
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*\.zip", archive_name):
            raise ValueError(f"Invalid archive name: {archive_name}")
        archive = source / archive_name
        entry = manifest["entry"]
        if (archive.stat().st_size != entry["image_download_size"]
                or digest(archive, "sha256") != entry["image_download_sha256"]):
            raise ValueError(f"Invalid archive: {archive}")

        if rehearsal:
            folder = f"{ROOT}/octopi-ci-rehearsal/{token}"
        else:
            folder = (LEPOTATO_NIGHTLY if target == "lepotato" else NIGHTLY[arch]) if channel == "nightly" else ROOT
            if channel == "rc":
                folder += "/rcs"
        prefix = "" if channel == "stable" else f"{today}_"
        name = (f"{prefix}{archive.stem}-build-{build_id}.zip" if build_id
                else f"{prefix}{archive.stem}-gha-{token}-{arch}.zip")
        label = {"nightly": "Nightly", "rc": "RC", "stable": "Stable"}[channel]
        bits = " 64-bit" if arch == "arm64" else ""
        entry = dict(entry, url=f"{WEB}{folder}/{name}", release_date=today,
                     devices=devices, name=f"OctoPi version {manifest['version']}{bits} ({label})")
        if target == "lepotato":
            entry["name"] = f"OctoPi version {version} for Le Potato (Beta, {label})"
            entry.pop("init_format", None)
        if build_id:
            entry["octopi_build_run"] = int(manifest["run_id"])
            images[target]["public_entry"] = entry
        entries.append(entry)
        if target != "lepotato":
            feed_entries.append(entry)
        uploads.append((archive, f"{folder}/{name}"))
        output = work / target
        output.mkdir()
        md5 = output / f"{name}.md5"
        md5.write_text(f"{digest(archive, 'md5')}  {name}\n")
        uploads.append((md5, f"{folder}/{md5.name}"))
        snippet = output / (f"{today}_{target}_rpi-imager-snipplet.json" if rehearsal else
                            f"{today}_rpi-imager-snipplet.json" if channel == "nightly"
                            else f"{name[:-4]}_rpi-imager-snipplet.json")
        write_json(snippet, dict(entry, url=name.removeprefix(prefix)))
        uploads.append((snippet, f"{folder}/{snippet.name}"))
        uploads.append((source / "provenance.json", f"{folder}/{name}.provenance.json"))
        sidecar = source / f"ffmpeg-hls-{'arm' if arch == 'armhf' else 'aarch64'}.tar.gz"
        if sidecar.is_file() and (not rehearsal or target != "lepotato"):
            uploads.append((sidecar, f"{folder}/{prefix}{sidecar.name}"))
    if build_id:
        manifest = work / f"build-{build_id}.json"
        write_json(manifest, {"build_id": build_id, "channel": "nightly", "images": images})
        folder = f"{ROOT}/octopi-ci-rehearsal/{token}" if rehearsal else NIGHTLY["armhf"]
        uploads.append((manifest, f"{folder}/{manifest.name}"))
        print(f"OctoPi build ID: {build_id}")
    return token, entries, feed_entries, uploads


def lepotato_entries(entries):
    return [entry for entry in entries if "aml-s905x-cc" in entry.get("devices", [])]


def merge_lepotato_feed(previous, entries):
    """Keep one Le Potato entry per directory, newest publish wins."""
    def folder(entry):
        return urlsplit(entry["url"]).path.rsplit("/", 1)[0]

    fresh = {folder(entry) for entry in entries}
    return {"os_list": entries + [entry for entry in previous.get("os_list", [])
                                 if folder(entry) not in fresh]}


def update_feed(previous, channel, entries):
    folders = {"stable": {ROOT}, "rc": {f"{ROOT}/rcs"},
               "nightly": {*NIGHTLY.values(), LEPOTATO_NIGHTLY}}
    current_urls = {entry["url"] for entry in entries}
    keep, prior_nightlies = [], []
    retained = set()
    for entry in previous["os_list"]:
        path = urlsplit(entry["url"]).path
        folder, name = path.rsplit("/", 1)
        if folder not in folders[channel]:
            keep.append(entry)
        # Keep one previously verified nightly per architecture. Do not carry
        # the unverified Jenkins entries into the new nightly feed.
        elif (channel == "nightly" and folder != LEPOTATO_NIGHTLY
              and folder not in retained
              and entry["url"] not in current_urls
              and re.search(rf"-(?:gha-\d+-\d+-arm(?:hf|64)|build-{BUILD_ID})\.zip$", name)):
            prior_nightlies.append(entry)
            retained.add(folder)
    if channel == "nightly":
        return dict(previous, os_list=keep + entries + prior_nightlies)
    return dict(previous, os_list=entries + keep)


def publish(sftp, token, entries, uploads, *feeds):
    for path, destination in uploads:
        sftp.upload(path, destination, token)
    for entry in entries:
        check_public(entry)
    for feed, destination in feeds:
        sftp.upload(feed, destination, token)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("channel", choices=["nightly", "rc", "stable"])
    parser.add_argument("--preview", action="store_true")
    parser.add_argument("--rehearsal", action="store_true",
                        help="Upload to a scratch directory and never touch the live feed")
    args = parser.parse_args()
    today = datetime.now(timezone.utc).date().isoformat()
    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory)
        token, entries, feed_entries, uploads = prepare(
            args.channel, Path("artifacts"), work, today, os.environ, args.rehearsal)
        if args.preview:
            with urlopen(WEB + FEED, timeout=30) as response:
                previous = json.load(response)
            output = Path("preview")
            output.mkdir()
            write_json(output / "uploads.json",
                       [destination for _, destination in uploads] + [FEED, LEPOTATO_FEED])
            try:
                with urlopen(WEB + LEPOTATO_FEED, timeout=30) as response:
                    previous_lepotato = json.load(response)
            except OSError:
                previous_lepotato = {"os_list": []}
            write_json(output / Path(LEPOTATO_FEED).name,
                       merge_lepotato_feed(previous_lepotato, lepotato_entries(entries)))
            write_json(output / Path(FEED).name, update_feed(previous, args.channel, feed_entries))
        elif args.rehearsal:
            sftp = Sftp(work)
            try:
                publish(sftp, token, entries, uploads)
            finally:
                sftp.close()
            output = Path("preview")
            output.mkdir(exist_ok=True)
            write_json(output / Path(FEED).name, {"os_list": feed_entries})
            write_json(output / Path(LEPOTATO_FEED).name,
                       {"os_list": lepotato_entries(entries)})
            write_json(output / "uploads.json", [destination for _, destination in uploads])
            print("Rehearsal complete; live feed untouched.")
        else:
            sftp = Sftp(work)
            try:
                previous = sftp.get_feed(work / "previous-feed.json")
                if is_published(previous, int(os.environ["OCTOPI_RUN_ID"]), args.channel):
                    print("Already published; no upload.")
                    return
                feed = work / Path(FEED).name
                write_json(feed, update_feed(previous, args.channel, feed_entries))
                lepotato_feed = work / Path(LEPOTATO_FEED).name
                write_json(lepotato_feed, merge_lepotato_feed(
                    sftp.get_optional_feed(LEPOTATO_FEED), lepotato_entries(entries)))
                publish(sftp, token, entries, uploads, (feed, FEED),
                        (lepotato_feed, LEPOTATO_FEED))
            finally:
                sftp.close()


if __name__ == "__main__":
    main()
