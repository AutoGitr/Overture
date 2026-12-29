---
sidebar_position: 1
title: Upgrade
description: Moving to a new release, and back again.
---

# Upgrade

Read the [changelog](../changelog.md) first; each
[release](https://github.com/AutoGitr/Overture/releases) carries its section.

- **Docker:** run `docker compose pull && docker compose up -d`.
- **Linux service:** extract the new archive and run its `install.sh`. If the
  new version fails to start, the service stays stopped: read the journal, fix
  the cause and run the installer again. The previous version is kept.

From 0.3 or earlier, start 0.4, 0.5 or 0.6 once first: each moves the uploads
those versions kept in the image cache to `uploads/`, which later releases
expect. Later releases leave them in the old `images/` folder.

The database upgrades on start, after a
[backup](backup-and-restore.md). An upgraded database opens only in that
version or newer: an older one stops at start and names the backup to restore.
So to go back, restore that backup and run the old version: its version tag in
place of `0` in `compose.yaml` for Docker, or
`sudo ln -sfn /opt/overture/<previous-version> /opt/overture/current && sudo systemctl restart overture`
for the service.

## Version lines

Overture follows [Semantic Versioning](https://semver.org/). While it is
0.x, a minor release may change settings, the database or the API, and the
changelog lists each such change under 🚨 Breaking Changes; a patch release
never does. The supplied Compose file follows the `0` tag, which gets every
0.x release. See [Support](../support.md) for which releases get fixes.
