"""Select a verified OctoPi build without trusting artifact-supplied metadata."""

import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import subprocess
from urllib.parse import quote
from urllib.request import urlopen


REPO = "guysoft/OctoPi"
API = f"repos/{REPO}"
WORKFLOW = ".github/workflows/build.yml"
FEED_URL = "https://unofficialpi.org/rpi-imager/rpi-imager-octopi.json"


def api(path):
    return json.loads(subprocess.check_output(["gh", "api", f"{API}/{path}"]))


def check_run(run, channel, live):
    if (run["path"] != WORKFLOW or run["head_repository"]["full_name"] != REPO
            or run["status"] != "completed" or run["conclusion"] != "success"):
        raise ValueError("Requires a successful OctoPi Build Image run")
    if not live:
        return
    if channel == "nightly":
        if run["head_branch"] != "devel" or run["event"] == "pull_request":
            raise ValueError("Live nightly requires a successful OctoPi devel build")
    else:
        if run["event"] != "push":
            raise ValueError("Live RC and stable require a tag push build")
        tag = quote(run["head_branch"], safe="")
        if api(f"commits/tags/{tag}")["sha"] != run["head_sha"]:
            raise ValueError("Release tag does not match the successful build")


def is_published(feed, run_id, channel):
    folder = {"nightly": r"nightly(?:-arm64)?/", "rc": r"rcs/", "stable": ""}[channel]
    pattern = rf"https://unofficialpi\.org/Distros/OctoPi/{folder}[^/]+-gha-(\d+)-\d+-arm(?:64|hf)\.zip"
    for entry in feed["os_list"]:
        if channel == "nightly" and entry.get("octopi_build_run", 0) >= run_id:
            return True
        match = re.fullmatch(pattern, entry["url"])
        if match and (int(match[1]) == run_id or (channel == "nightly" and int(match[1]) > run_id)):
            return True
    return False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("channel", choices=["nightly", "rc", "stable"])
    parser.add_argument("--run-id", type=int)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--rehearsal", action="store_true")
    args = parser.parse_args()
    if args.run_id:
        run = api(f"actions/runs/{args.run_id}")
    else:
        if not args.live or args.channel != "nightly":
            parser.error("Only automatic nightly publishing can omit the run ID")
        recent = api("actions/workflows/build.yml/runs?branch=devel&event=schedule&per_page=1")
        runs = recent["workflow_runs"]
        cutoff = datetime.now(timezone.utc) - timedelta(hours=30)
        if (not runs or runs[0]["conclusion"] != "success"
                or datetime.fromisoformat(runs[0]["created_at"]) < cutoff):
            print("No recent successful scheduled OctoPi build; no upload.")
            return
        run = runs[0]
    if args.rehearsal:
        check_run(run, args.channel, live=False)
        print("Rehearsal: any green Build Image run is allowed")
    else:
        check_run(run, args.channel, args.live)
    if args.live and not args.rehearsal:
        with urlopen(FEED_URL, timeout=30) as response:
            if is_published(json.load(response), run["id"], args.channel):
                print("This build or a newer one is already published; no upload.")
                return

    artifacts = api(f"actions/runs/{run['id']}/artifacts")["artifacts"]
    names = {item["name"] for item in artifacts if not item["expired"]}
    if not {"octopi-publish-armhf", "octopi-publish-arm64"} <= names:
        raise ValueError("Both OctoPi publish artifacts must be available")
    with Path(os.environ["GITHUB_OUTPUT"]).open("a") as output:
        print(f"run_id={run['id']}\nsha={run['head_sha']}\nattempt={run['run_attempt']}", file=output)
    print(f"Selected {run['html_url']} (attempt {run['run_attempt']})")


if __name__ == "__main__":
    main()
