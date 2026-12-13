---
sidebar_position: 2
title: Docker
description: Run Overture with Docker Compose or from Unraid's Community Apps.
---

# Docker

For Linux `amd64` and `arm64`: `ghcr.io/autogitr/overture`, or
`autogitr/overture` on Docker Hub. `1.2.3` is one release, `1.2` and `1` follow
their line, and `latest` the newest release. The supplied Compose file uses
`0`: every 0.x release, so read the [changelog](../changelog.md) before you
update.

## Steps

1. Download [`compose.yaml`](https://github.com/AutoGitr/Overture/blob/main/compose.yaml).
2. Download [`.env.example`](https://github.com/AutoGitr/Overture/blob/main/.env.example),
   save it as `.env`, and configure your environment (see
   [Environment variables](environment-variables.md)).
3. In `compose.yaml`, map your media under `volumes` at the path your media
   server reports: if Plex sees `/media/Movies/Inception (2010)`, mount the
   folder holding `Movies` at `/media`.

   ```yaml
   services:
     overture:
       volumes:
         - "./config:/config"
         - "/path/to/media:/media"
   ```

4. Create the config directory owned by the container user (`1000:1000`, or
   whatever `user:` says), and give that user read and write access to your
   media:

   ```sh
   mkdir -p config && sudo chown 1000:1000 config
   ```

5. Set `APP_PASSWORD_HASH` as described under
   [Password](authentication.md#password).

6. Start Overture and open `http://localhost:5885`:

   ```sh
   docker compose up -d
   ```

   The port is bound to localhost. To reach it from elsewhere, publish
   `"5885:5885"` or use a [reverse proxy](reverse-proxy.md).

## Unraid

Install **Overture** from **Apps** in Unraid. The
[template](https://github.com/AutoGitr/unraid-templates) runs the same image as
`99:100`, Unraid's `nobody:users`, with the same restrictions as the Compose
file.

1. Set **Config** to a folder on a local disk or pool, and **Media** to your
   media share at the container path your media server uses, such as
   `/data/media`. Both must be writable by `99:100`.
2. Fill in the settings. Jellyfin, Emby and path maps are under
   **Show more settings**; [Media servers](media-servers.mdx) explains them.

## The Compose file

The supplied file runs read-only as an unprivileged user without
capabilities, with limited CPU, memory, processes and logs:

```yaml
services:
  overture:
    image: "ghcr.io/autogitr/overture:0"
    container_name: "overture"
    restart: "unless-stopped"
    user: "1000:1000"
    cap_drop:
      - "ALL"
    security_opt:
      - "no-new-privileges:true"
    read_only: true
    init: true
    ports:
      - "127.0.0.1:5885:5885"
    env_file: ".env"
    volumes:
      - "./config:/config"
      # The container path must be the one your media server reports for your media.
      - "/path/to/media:/media"
    tmpfs:
      - "/tmp:rw,noexec,nosuid,nodev,size=512m,mode=1777"
    logging:
      driver: "json-file"
      options:
        max-file: "3"
        max-size: "10m"
    cpus: 2.0
    mem_limit: "2g"
    mem_reservation: "512m"
    pids_limit: 256
    stop_grace_period: "60s"
    ulimits:
      nofile:
        hard: 65536
        soft: 65536
```

The image fixes its listening address and config folder; change the
published port instead. yt-dlp's and Deno's caches live in `/config/cache`.

## NAS mounts and permissions

- Keep `./config` on a local disk: SQLite needs reliable locking, which SMB and
  NFS do not give.
- Mount the media share on the host and bind it at the path your media server
  reports.
- Set `user:` to the owner of the media folders, and `chown` `./config` to
  match.

## Docker secrets

Any setting can come from a
[Compose secret](https://docs.docker.com/compose/how-tos/use-secrets/) named
after it in lowercase; leave it empty in `.env`.

```yaml
services:
  overture:
    secrets: [media_server_plex_api_key]
secrets:
  media_server_plex_api_key:
    file: ./secrets/media_server_plex_api_key
```

A secret that is a link to a file outside `/run/secrets` in the container is
skipped with a warning.

## Verify the image

Releases are signed with Sigstore; see
[Verify a release](../administration/verify-a-release.md).
