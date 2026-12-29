# OctoPi-CI

OctoPi builds and tests images in [`guysoft/OctoPi`](https://github.com/guysoft/OctoPi).
This repository downloads the tested ZIPs, checks their provenance, and publishes
to `unofficialpi.org`. It never rebuilds images.

## Release a tested nightly

New nightlies contain three targets: Raspberry Pi armhf, Raspberry Pi arm64,
and Le Potato (Debian 13, beta). The publish log prints a build ID of the form
`<short OctoPi commit>-<digest prefix>`. The digest comes from the three ZIP
SHA-256 hashes. The manifest is at `/Distros/OctoPi/nightly/build-<build-id>.json`.

1. Select a green nightly and test its images, including a first boot on real
   Le Potato hardware. The Raspberry Pi arm64 QEMU test does not cover this board.
2. In **Promote OctoPi**, select `rc`, enter the nightly build ID as `source`,
   and enter `rc1` (or the next RC number) as `candidate`. Preview first, then
   rehearse in the scratch folder before publishing to `/Distros/OctoPi/rcs/`.
3. Announce the RC with ZIP and MD5 links from
   `/Distros/OctoPi/rcs/octopi-<version>-rc<N>.json`. If it needs a fix, choose
   a new nightly and promote it to the next RC number.
4. After approval, select `stable`, enter the published RC (e.g. `1.2.0-rc1`)
   as `source`, and leave `candidate` blank. Preview, then publish.

Promotion verifies all three source ZIPs and the public destination ZIPs before
changing the Imager feed. Filenames change but the ZIP bytes and build ID stay
the same, without a tag or rebuild. Once promoted, the RC is the stable source,
even after nightly archives and Actions artifacts expire. The live and scratch
modes use the existing `unofficialpi` environment and publishing switches.

## Preview without publishing

Run **Publish OctoPi** from Actions with an OctoPi `Build Image` run ID and leave
`publish` unchecked. The run must be green and contain both `octopi-publish-*`
artifacts. The preview reads the public Raspberry Pi Imager feed over HTTPS and
produces an `unofficialpi-preview` artifact. It never connects to SFTP.
Run `46250177972` is the original pre-merge test build (while artifacts last).

## SFTP smoke test

Run **SFTP smoke test** from Actions with an existing, unpublished test path,
for example `/Distros/OctoPi/octopi-ci-smoke`. It writes a small `.txt` through
the same atomic-rename path the publisher uses, then verifies it over HTTPS.
It refuses paths outside `/Distros/`, anything under `nightly`, `nightly-arm64`,
or `/rpi-imager/`, and any image or feed file extension.

If the built-in token cannot download across repositories, set
`OCTOPI_ACTIONS_READ_TOKEN` to a fine-grained token with **Actions: read** access
to `guysoft/OctoPi` only. No token is needed in the OctoPi workflow.

## Full-size rehearsal

Dispatch **Publish OctoPi** with a run ID, `rehearsal` checked, and `publish`
unchecked. It downloads both real ZIPs, uploads them to
`/Distros/OctoPi/octopi-ci-rehearsal/<run>-<attempt>/`, verifies both over
public HTTPS, and emits the feed it would have written as the
`rehearsal-feed` artifact. The live feed and nightly directories are never
touched. It requires repository variable `UNOFFICIALPI_REHEARSAL_ENABLED=true`
and moves roughly 2.8 GB each way, so delete the scratch directory afterwards.

## Live cutover

1. All publishing jobs use the single `unofficialpi` environment. Keep it
   available to `main`. Add required
   reviewers if you want a manual gate on every publish.
2. In `unofficialpi`, set variables `UNOFFICIALPI_SFTP_HOST` and
   `UNOFFICIALPI_SFTP_USER`. Set secrets `UNOFFICIALPI_SFTP_KNOWN_HOSTS` (a
   verified OpenSSH known_hosts entry) and exactly one of
   `UNOFFICIALPI_SFTP_PASSWORD` (accepts the existing Jenkins credential)
   or `UNOFFICIALPI_SFTP_KEY` (an unencrypted SSH private key).
   Confirm with the SFTP smoke test before cutover.
3. After OctoPi emits the publish artifacts on `devel`, back up the live feed.
   Pause `OctoPi - Both` in Jenkins and drain any OctoPi publish or feed jobs.
   Keep the shared Jenkins pipelines for other distros.
4. Set repository variable `UNOFFICIALPI_MANUAL_PUBLISH_ENABLED=true` and
   dispatch an approved nightly publish using a successful OctoPi `devel`
   run ID (any green `devel` build, not just a scheduled one). Feature branch
   builds can preview or rehearse. RC and stable use the manual promotion
   workflow above.
5. Check both downloads in Raspberry Pi Imager, then set repository variable
   `UNOFFICIALPI_PUBLISH_ENABLED=true`.
6. Publishing is event driven: a scheduled OctoPi `devel` build that passes
   dispatches `octopi-build` here and publishes immediately. OctoPi needs secret
   `OCTOPI_CI_DISPATCH_TOKEN` (fine-grained token, **Contents: write** on this
   repository). If the dispatch is lost, the daily 08:35 UTC sweep publishes the
   newest successful scheduled build instead; reruns are no-ops once published.

| Channel | `unofficialpi.org` directory |
| --- | --- |
| armhf nightly | `/Distros/OctoPi/nightly/` |
| arm64 nightly | `/Distros/OctoPi/nightly-arm64/` |
| Le Potato nightly | `/Distros/OctoPi/debian_lepotato/nightly/` |
| RC | `/Distros/OctoPi/rcs/` |
| Stable | `/Distros/OctoPi/` |

Le Potato is an AML-S905X-CC board, not a Raspberry Pi. Its ZIP, MD5 and
snippet are still published and verified, and it stays in the build ID manifest
so it can be promoted with the other two images. It is deliberately left out of
`os_list` in `/rpi-imager/rpi-imager-octopi.json`: that file is a Raspberry Pi
Imager repository, and the Imager schema describes `devices` as Raspberry Pi
models.

Instead, Le Potato is listed in `/rpi-imager/rpi-imager-octopi-lepotato.json`,
which the unofficial imager feed
(`guysoft/pi-imager-web`) shows under **Unofficial**. That feed keeps one Le
Potato entry per directory, so the newest nightly and a promoted RC can both be
listed.

After a successful publish, the cleanup step removes `-gha-` ZIPs and sidecars
that are neither in the live feed nor newer than 7 days, and rehearsal uploads
older than 1 day. It never touches Jenkins-era files, stable images, or anything
the feed references, and it is non-fatal.

The public ZIPs must match their SHA-256 checksums before the publisher
atomically replaces `/rpi-imager/rpi-imager-octopi.json`. The nightly feed keeps
stable and RC entries and one previous Actions nightly per architecture. Le
Potato entries are dropped from that feed on every publish. HTTPS
readback roughly doubles transfer for each published build. ZIPs already on
disk are not pruned by this workflow.

If publish fails, leave the last verified feed in place and inspect the run.
To pause production, disable both repository publish variables. Do not resume
the stale OctoPi Jenkins publishing path.

## Local tests

```sh
uv run --with pytest pytest
```
