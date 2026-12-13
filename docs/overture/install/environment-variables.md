---
sidebar_position: 4
title: Environment variables
description: Every setting Overture reads at start.
---

# Environment variables

These set up connections, sign-in and the runtime; everything else is in
[Settings](../features/settings.md). Docker reads them from `.env` or
[secrets](docker.md#docker-secrets), the Linux service from its
[settings file](linux-service.md#settings-file). Empty means unset. Start from
[`.env.example`](https://github.com/AutoGitr/Overture/blob/main/.env.example).

## Media servers and services

`<NAME>` is a name from `MEDIA_SERVERS` in capitals, so
`MEDIA_SERVERS=Plex,Living_Room` reads `MEDIA_SERVER_PLEX_URL` and
`MEDIA_SERVER_LIVING_ROOM_URL`. See [Media servers](media-servers.mdx).

| Variable                               | Required        | Default | Description                                                                                                                          |
| -------------------------------------- | --------------- | ------- | ------------------------------------------------------------------------------------------------------------------------------------ |
| `MEDIA_SERVERS`                        | Yes             |         | Names of your media servers, comma-separated, the lead first; `none` for no server                                                   |
| `MEDIA_SERVER_<NAME>_TYPE`             | For each server |         | `plex`, `jellyfin` or `emby`                                                                                                         |
| `MEDIA_SERVER_<NAME>_URL`              | For each server |         | Server address with protocol, port and any base path                                                                                 |
| `MEDIA_SERVER_<NAME>_API_KEY`          | For each server |         | Server token or API key                                                                                                              |
| `MEDIA_SERVER_<NAME>_VERIFY_TLS`       | No              | `true`  | `false` only for a self-signed certificate; keep it on for Plex                                                                      |
| `MEDIA_SERVER_<NAME>_PATH_MAP`         | No              |         | `server_path=local_path` pairs, comma-separated, for folders the server sees at another path                                         |
| `MEDIA_SERVER_<NAME>_COLLECTIONS_PATH` | No              |         | Jellyfin only, refused for other servers: local mount of its collections directory, used to write BoxSet themes                      |
| `TMDB_READ_ACCESS_TOKEN`               | No              |         | TMDB art, titles, lists and search: the **API Read Access Token** under **Settings → API** on themoviedb.org; the API key is refused |
| `MDBLIST_API_KEY`                      | No              |         | MDBList lists in collections                                                                                                         |
| `RADARR_URL`                           | No              |         | Radarr address with protocol, port and base path, such as `http://192.0.2.10:7878`                                                   |
| `RADARR_API_KEY`                       | If using Radarr |         | Radarr API key                                                                                                                       |
| `RADARR_VERIFY_TLS`                    | No              | `true`  | `false` only for a self-signed certificate                                                                                           |
| `SONARR_URL`                           | No              |         | Sonarr address with protocol, port and base path, such as `http://192.0.2.10:8989`                                                   |
| `SONARR_API_KEY`                       | If using Sonarr |         | Sonarr API key                                                                                                                       |
| `SONARR_VERIFY_TLS`                    | No              | `true`  | `false` only for a self-signed certificate                                                                                           |
| `NOTIFY_URL`                           | No              |         | Where finished runs are announced; see [Notifications](../features/notifications.md)                                                 |

## Sign-in

| Variable              | Required           | Default            | Description                                                                                                                                 |
| --------------------- | ------------------ | ------------------ | ------------------------------------------------------------------------------------------------------------------------------------------- |
| `AUTH_MODE`           | No                 | `password`         | `password`, `oidc`, `both` or `none`                                                                                                        |
| `APP_PASSWORD_HASH`   | `password`, `both` |                    | [Password](authentication.md#password) hash                                                                                                 |
| `OIDC_ISSUER_URL`     | `oidc`, `both`     |                    | Exact [OIDC](authentication.md#sso-with-openid-connect) issuer, with any path and trailing slash (Authentik: `.../application/o/overture/`) |
| `OIDC_CLIENT_ID`      | `oidc`, `both`     |                    | OIDC client ID                                                                                                                              |
| `OIDC_CLIENT_SECRET`  | `oidc`, `both`     |                    | OIDC client secret                                                                                                                          |
| `OIDC_DISPLAY_NAME`   | No                 | `Sign in with SSO` | Sign-in button text, up to 80 characters                                                                                                    |
| `OIDC_AUTO_LOGIN`     | No                 | `false`            | Send visitors straight to the provider; `/login?autologin=0` opens the login page                                                           |
| `APP_URL`             | `oidc`, `both`     |                    | The public origin behind a [reverse proxy](reverse-proxy.md)                                                                                |
| `SESSION_EXPIRY_DAYS` | No                 | `7`                | Days a sign-in lasts                                                                                                                        |
| `TRUSTED_PROXY_CIDRS` | No                 |                    | Comma-separated proxy addresses or networks whose `X-Forwarded-For` names the client that sign-in attempts are limited by                   |

## Runtime

| Variable                 | Required | Default                   | Description                                                                                                                   |
| ------------------------ | -------- | ------------------------- | ----------------------------------------------------------------------------------------------------------------------------- |
| `TZ`                     | No       | `UTC`                     | IANA time zone of the server's clock: cron schedules, log lines, backup names and dates in criteria; pages use your browser's |
| `LOG_LEVEL`              | No       | `info`                    | `debug`, `info`, `warning`, `error` or `critical`                                                                             |
| `LOG_COLOUR`             | No       | `true` (service: `false`) | Colour log lines; set `false` for plain text                                                                                  |
| `IMAGE_WORKERS`          | No       | `1`                       | Processes that decode, hash and draw images (1-32), about 60 MB each; more than the CPU count gains nothing                   |
| `ART_DOWNLOAD_WORKERS`   | No       | `1`                       | Parallel art downloads (1-10); keep low to avoid rate limits                                                                  |
| `THEME_DOWNLOAD_WORKERS` | No       | `1`                       | Parallel theme downloads (1-4); YouTube blocks addresses that download too fast                                               |
| `YOUTUBE_COOKIES_FILE`   | No       |                           | A `cookies.txt` that signs theme downloads in to YouTube; see [Themes](../features/themes.md#sign-in-to-youtube)              |

The Linux service reads a few more; see
[Settings file](linux-service.md#settings-file).
