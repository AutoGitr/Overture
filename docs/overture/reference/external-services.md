---
sidebar_position: 3
title: External services
description: What Overture takes from and sends to TMDB, Mediux, MDBList, OvertureDB, YouTube, Radarr, Sonarr and notification services.
---

# External services

Every service Overture talks to besides your
[media servers](media-servers.md), what it is used for and where it stops. The
settings are described in
[Environment variables](../install/environment-variables.md).

## At a glance

| Service               | Needs                                    | Used for                                                                    | Overture writes to it       |
| --------------------- | ---------------------------------------- | --------------------------------------------------------------------------- | --------------------------- |
| TMDB                  | `TMDB_READ_ACCESS_TOKEN`                 | Art, title facts, lists, charts, people, search                             | Never                       |
| Mediux                | Nothing; on by default                   | Art and Sets                                                                | Never                       |
| MDBList               | `MDBLIST_API_KEY`                        | Lists                                                                       | Never                       |
| OvertureDB            | Nothing; on by default                   | Art, themes, **No theme** flags, collection presets                         | Never; you submit the issue |
| ThemerrDB             | Nothing; comes with OvertureDB           | Themes                                                                      | Never                       |
| YouTube               | Nothing; `YOUTUBE_COOKIES_FILE` optional | Theme search, previews and downloads                                        | Never                       |
| Radarr                | `RADARR_URL`, `RADARR_API_KEY`           | Tags of movies, requests for missing movies                                 | Movies and tags             |
| Sonarr                | `SONARR_URL`, `SONARR_API_KEY`           | Tags of shows, requests for missing shows                                   | Shows and tags              |
| plex.tv               | A Plex server                            | Finding the server's verified `*.plex.direct` address                       | Never                       |
| Image hosts           | Nothing                                  | Downloading the art you choose                                              | Never                       |
| Notification services | `NOTIFY_URL`                             | Announcing finished runs; see [Notifications](../features/notifications.md) | The message                 |

## Art and themes

| Offers                        | Media servers | TMDB                                          | Mediux                                 | OvertureDB                | ThemerrDB | YouTube |
| ----------------------------- | ------------- | --------------------------------------------- | -------------------------------------- | ------------------------- | --------- | ------- |
| Title posters and backgrounds | Yes           | Yes                                           | Yes                                    | Yes                       | No        | No      |
| Season posters                | Yes           | Yes                                           | Yes                                    | Yes                       | No        | No      |
| Title themes                  | No            | No                                            | No                                     | Yes                       | Yes       | Yes     |
| Collection art                | Yes           | A franchise's or a member's, a person's photo | A franchise's                          | Yes                       | No        | No      |
| Collection themes             | No            | No                                            | No                                     | Yes                       | Yes       | By hand |
| Filled in without you by      | Sync¹         | Collections, by **Automatic art**             | Assets, **Automatic art**, once ticked | Assets, **Automatic art** | Assets    | Assets  |

¹ An empty slot takes the public link of the image a server shows, such as a
TMDB poster.

### What Mediux is told

While **Show art from Mediux** is on, opening the art tab of a title or
collection looks it up on `api.mediux.io` by its TMDB, IMDb or TVDB ID, as do
local art matching and runs that use Mediux. Opening a Set asks for it by its
ID, and a run that fills a season poster asks which Set the show's Mediux art is
from, by the images' IDs. Overture also names itself and its version. Nothing
else is sent, and a title with no such ID is never looked up.
Assets runs first read Mediux's index of every title it has art for, so a title
without any is not looked up.

### Links you can paste

Any public JPEG or PNG link of up to 20 MiB works. These hosts are recognised,
so the link is saved as the full-size original with its source's name:

| Source                          | Host                      | Accepted by OvertureDB |
| ------------------------------- | ------------------------- | ---------------------- |
| TMDB                            | `image.tmdb.org`          | Yes                    |
| ThePosterDB                     | `theposterdb.com`         | Yes                    |
| fanart.tv                       | `assets.fanart.tv`        | Yes                    |
| TVDB                            | `artworks.thetvdb.com`    | Yes                    |
| Plex                            | `metadata-static.plex.tv` | Yes                    |
| Mediux                          | `img.mediux.io`           | Yes                    |
| Amazon                          | `m.media-amazon.com`      | No                     |
| OvertureDB's own preset artwork | `autogitr.github.io`      | No                     |
| Anything else                   |                           | No                     |

## Lists and metadata

| Subject                      | TMDB                                                       | MDBList                                | Radarr and Sonarr                      |
| ---------------------------- | ---------------------------------------------------------- | -------------------------------------- | -------------------------------------- |
| Collections can follow       | Franchises, lists, charts, title lists, a person's credits | Public lists, by ID, link or search    | Tags                                   |
| Not available                | Private lists                                              | Official lists and franchise pages     | Their own collections and import lists |
| Titles are matched by        | TMDB ID                                                    | TMDB ID                                | TMDB, TVDB or IMDb ID                  |
| Most per condition           | 1,000 titles, 50 lists, or the first 500 of a chart        | 50 lists, of up to 100,000 titles each | 100 tags                               |
| Order for a **Custom** sort  | As TMDB lists them; a person's credits by release          | By rank                                | None                                   |
| Description for **Summary**  | A franchise's or list's, a person's biography              | The list's                             | None                                   |
| Finds missing titles         | Yes                                                        | Yes                                    | No; it receives the requests           |
| Facts stored with each title | See below                                                  | None                                   | None                                   |
| When a lookup fails          | The collection keeps its members                           | The collection keeps its members       | The collection keeps its members       |

[Lists and tags](collections.mdx#lists-and-tags) shows which hold movies and
which shows, and [TMDB charts](collections.mdx#tmdb-charts) names the charts.

### Title facts from TMDB

A full Sync reads each title's facts, and again once they are a week old.

| Fact                                                              | Movies | Shows | Used for                                   |
| ----------------------------------------------------------------- | ------ | ----- | ------------------------------------------ |
| Original language, origin country, keywords, production companies | Yes    | Yes   | Criteria, sets                             |
| Rating and votes                                                  | Yes    | Yes   | Criteria                                   |
| Services streaming it by subscription, in the **TMDB region**     | Yes    | Yes   | Criteria, sets                             |
| Franchise                                                         | Yes    | No    | Criteria, sets                             |
| Network and status                                                | No     | Yes   | Criteria, sets                             |
| Last air date                                                     | No     | Yes   | Criteria                                   |
| Missing IMDb and TVDB IDs                                         | Yes    | Yes   | Matching titles with the catalog and lists |

## Requests

| Subject             | Radarr                                           | Sonarr                                            |
| ------------------- | ------------------------------------------------ | ------------------------------------------------- |
| API                 | v3                                               | v3                                                |
| Titles are added by | TMDB ID                                          | TVDB ID                                           |
| Added as            | Monitored, tagged `overture`                     | Monitored, tagged `overture`, with season folders |
| Your settings       | Quality profile, **Search when added**           | Quality profile, **Search when added**            |
| Root folder         | The one holding most of the library's titles     | The one holding most of the library's titles      |
| Member tags         | Added to members, removed from titles that leave | Added to members, removed from titles that leave  |
| Never changed       | Titles already there, apart from a member tag    | Titles already there, apart from a member tag     |

## Reading and waiting

| Service           | How often it is read                                      | Limits                                                                      |
| ----------------- | --------------------------------------------------------- | --------------------------------------------------------------------------- |
| TMDB              | When needed; an answer is reused for 5 minutes            | Set by TMDB                                                                 |
| Mediux            | When needed; an answer is reused for 5 minutes            | Set by Mediux; its index is read again after an hour                        |
| MDBList           | When a collection using it syncs                          | Set by your MDBList plan                                                    |
| OvertureDB        | Daily, and only downloaded when it changed                | None                                                                        |
| YouTube           | When you open or search the theme tab, and in Assets runs | 20 results per search; 50 MiB per theme; at least 1 second between requests |
| Radarr and Sonarr | When a collection using them syncs or requests            | None                                                                        |
| Image hosts       | Once per image, then from the cache                       | 20 MiB per image; a host that rate-limits Overture is paused                |

Writes are never repeated. Overture spaces its requests to TMDB, Mediux, MDBList, Radarr and Sonarr, and tries a
read again up to three times when the service is busy or does not answer.
