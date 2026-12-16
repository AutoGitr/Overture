# Support

## Getting help

Open a [GitHub issue](https://github.com/AutoGitr/Overture/issues/new/choose) for
bugs and suggestions. Report security problems as described in
[SECURITY.md](SECURITY.md).

## Supported releases

Only the latest minor release of the latest major version gets security and
bug fixes; see [Version lines](https://autogitr.github.io/Overture/overture/administration/upgrade#version-lines).

## What is tested

| Area | Tested | Not supported |
| --- | --- | --- |
| Docker | Linux `amd64` and `arm64` images, started and exercised before each release | Kubernetes, Helm and Podman are untested |
| Native | `x86_64` and `arm64` Linux with systemd ([requirements](https://autogitr.github.io/Overture/overture/install/linux-service)), tested on Ubuntu 22.04, Debian 12 and the newest Ubuntu LTS and Debian stable | Windows, macOS, 32-bit ARM, musl or no systemd |
| Media servers | Contract tests against pinned Plex, Jellyfin and Emby API specs, plus manual tests of current releases, one server or several at once | - |
| Browsers | Chromium on desktop and mobile | Firefox and Safari are best effort |
| Storage | Database on a local disk; media on disks or shares with locking and atomic renames | Two Overture instances on the same files |

TMDB, OvertureDB and YouTube are external services. Overture's handling of a
supported service is in scope; the service's own availability is not.
