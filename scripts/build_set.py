"""Identity and filenames for the three images that ship together."""

import hashlib
import json
import re


ARCHES = {"armhf": "armhf", "arm64": "arm64", "lepotato": "arm64"}
BUILD_ID = r"[0-9a-f]{7}-[0-9a-f]{12}"
VERSION = r"\d+\.\d+\.\d+"


def identity(images):
    if set(images) != set(ARCHES):
        raise ValueError("Build must contain Raspberry Pi armhf, arm64 and Le Potato")
    for key in ("octopi_sha", "custompios_sha", "version", "run_id", "run_attempt"):
        if len({image[key] for image in images.values()}) != 1:
            raise ValueError(f"Build images disagree on {key}")
    first = images["armhf"]
    for target, image in images.items():
        arch = ARCHES[target]
        suffix = "lepotato" if target == "lepotato" else "lite"
        pattern = rf"octopi-[a-z0-9]+-{arch}-{suffix}-{re.escape(first['version'])}\.zip"
        if (image["architecture"] != arch or image["target"] != target
                or not re.fullmatch(pattern, image["archive"])):
            raise ValueError(f"Unexpected archive for {target}")
    for key in ("octopi_sha", "custompios_sha"):
        if not re.fullmatch(r"[0-9a-f]{40}", first[key]):
            raise ValueError(f"Invalid {key}")
    if not re.fullmatch(VERSION, first["version"]):
        raise ValueError("Invalid version")
    hashes = {target: image["entry"]["image_download_sha256"] for target, image in images.items()}
    if not all(re.fullmatch(r"[0-9a-f]{64}", digest) for digest in hashes.values()):
        raise ValueError("Invalid ZIP SHA-256")
    # Neither the workflow run/attempt nor the public filenames are part of the identity.
    signature = hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest()
    return f"{first['octopi_sha'][:7]}-{signature[:12]}"
