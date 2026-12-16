---
sidebar_position: 3
title: Linux service
description: Install Overture as a systemd service from the self-contained archive.
---

# Linux service

For 64-bit Linux (`x86_64` or `arm64`) with systemd: Ubuntu 22.04 or newer,
Debian 12 or newer, or another system with glibc 2.35 or newer, such as Fedora
36+, RHEL 10+ or Arch. The archive bundles Python, FFmpeg and Deno, so it
installs offline. Generated art for Arabic and Hebrew titles
uses the system's FriBiDi library (`libfribidi0` or `fribidi`).

## Steps

1. Download the archive for your `uname -m` and its `.sha256` from the
   [latest release](https://github.com/AutoGitr/Overture/releases/latest)
   (or [verify](../administration/verify-a-release.md) its Sigstore bundle),
   then install it:

   ```sh
   sha256sum --check overture-<version>-linux-<arch>.tar.gz.sha256
   tar -xzf overture-<version>-linux-<arch>.tar.gz
   sudo bash overture-<version>-linux-<arch>/install.sh
   ```

   Setup asks for your [media server](media-servers.mdx), its key, the sign-in
   method and the listening address: `127.0.0.1:5885` is local only, `0.0.0.0`
   opens it to your network. Create `/etc/overture/overture.env` first to skip
   the questions.

2. Give the `overture` user read and write access to your media, with
   `--media-group <group>` when installing or an ACL:

   ```sh
   sudo setfacl -R -m u:overture:rwX -m d:u:overture:rwX /srv/media
   ```

3. Open `http://localhost:5885`, or the host's address if you opened it to
   the network.

## Paths

| Path                         | Contents                                        |
| ---------------------------- | ----------------------------------------------- |
| `/etc/overture/overture.env` | Settings, readable only by root and the service |
| `/var/lib/overture`          | Database, backups and caches                    |
| `/opt/overture/<version>`    | The installed and previous release              |

## Settings file

Edit `/etc/overture/overture.env` with `sudoedit` and restart, or run `sudo
overture setup` with the service stopped (Enter keeps a saved secret).
Variables set with `sudo systemctl edit overture` override the file. Besides
the [environment variables](environment-variables.md), the service reads:

| Variable               | Required | Default                      | Description                                                |
| ---------------------- | -------- | ---------------------------- | ---------------------------------------------------------- |
| `OVERTURE_HOST`        | No       | `127.0.0.1`                  | Listening address: an IP address or `localhost`            |
| `OVERTURE_PORT`        | No       | `5885`                       | Listening port                                             |
| `OVERTURE_CONFIG_DIR`  | No       | `/var/lib/overture`          | Database, backups and caches                               |
| `OVERTURE_CONFIG_FILE` | No       | `/etc/overture/overture.env` | Settings file; set it in the unit, or pass `--config-file` |

## Managing the service

Use `systemctl` to start, stop or restart it and `journalctl -u overture -f` to
follow its log. `sudo -u overture overture check` tests the configuration,
tools and permissions. See [Logs and health](../administration/logs-and-health.md).
