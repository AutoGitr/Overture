---
sidebar_position: 2
title: Backup and restore
description: Scheduled and manual database backups, retention, and how to restore one.
---

# Backup and restore

Backups of the database go to `backups` in the config folder
(`config/backups` for Docker, `/var/lib/overture/backups` for the service), by
schedule, from the **Backup** menu, and before every database upgrade. Your
uploaded images are in `uploads/` beside it and are never deleted. Copy both
off the host now and then.

## Retention

**Backups to keep** keeps the latest few, the newest of each recent day, week
and month, and the backups taken before the most recent **Upgrades** (3 by
default), applied after every backup and when saved. **Back up now** names any
backup it removed.

A pre-upgrade backup is named after the database version it holds, such as
`overture_<time>_at_d7b3e9a1c524.db`, and is the only backup the previous
release can open. Writing it removes only an earlier backup of the same
version, left by an upgrade that is tried again.

## Restore

Stop Overture, copy a backup over `overture.db` and delete its `-wal` and
`-shm` files. Restoring signs everyone out.

```sh
# Docker
docker compose down
cp config/backups/overture_<time>.db config/overture.db
rm -f config/overture.db-wal config/overture.db-shm
docker compose up -d
```

```sh
# Linux service
sudo systemctl stop overture
cd /var/lib/overture
sudo -u overture cp backups/overture_<time>.db overture.db
sudo rm -f overture.db-wal overture.db-shm
sudo systemctl start overture
```

A backup made by a newer version opens only in that version or newer; see
[Upgrade](upgrade.md).
