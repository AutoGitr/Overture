---
sidebar_position: 1
title: Media server comparison
description: What Overture reads, writes and can do on Plex, Jellyfin and Emby, side by side.
---

# Media server comparison

Everything that differs between Plex, Jellyfin and Emby in Overture, and what
they share. Setting them up is in [Media servers](../install/media-servers.mdx)
and [Media server settings](../install/server-settings.mdx). A collection on
Jellyfin or Emby is a BoxSet there.

## At a glance

| Capability                                        | Plex | Jellyfin | Emby |
| ------------------------------------------------- | ---- | -------- | ---- |
| Movie and show libraries                          | Yes  | Yes      | Yes  |
| Posters, backgrounds, season posters and themes   | Yes  | Yes      | Yes  |
| Delete the server's artwork                       | Yes¹ | Yes      | Yes  |
| Regular collections, with art                     | Yes  | Yes      | Yes  |
| Collection themes                                 | Yes  | Yes²     | No   |
| One collection across libraries, movies and shows | No   | Yes      | Yes  |
| Smart collections                                 | Yes  | No       | No   |
| Custom order and sorting beyond release and title | Yes  | No       | No   |
| Visibility, mode, Home order and filtering        | Yes  | No       | No   |
| Group separators                                  | Yes  | No       | No   |
| Labels on members                                 | Yes  | No       | No   |
| Play state, user rating, editions and versions    | Yes  | No       | No   |
| Full and incremental Sync, Assets, Audit, Renamer | Yes  | Yes      | Yes  |

¹ Plex Media Server 1.43.0 or later. ² With
[`COLLECTIONS_PATH`](../install/media-servers.mdx).

## Connection

| Subject            | Plex                                                                    | Jellyfin                                     | Emby                                         |
| ------------------ | ----------------------------------------------------------------------- | -------------------------------------------- | -------------------------------------------- |
| Credential         | Token of the server's owner                                             | API key                                      | API key                                      |
| Acts as            | The token's account                                                     | The server; an administrator for collections | The server; an administrator for collections |
| Address used       | The server's verified `*.plex.direct` address, else the one you set     | The one you set                              | The one you set, with or without `/emby`     |
| Other hosts needed | `plex.tv`, to find that address                                         | None                                         | None                                         |
| Links open         | `app.plex.tv`, or the server's own web app when it cannot be identified | The server's web app                         | The server's web app                         |

## What Sync reads

| Data                                                      | Plex                                 | Jellyfin                                    | Emby                                        |
| --------------------------------------------------------- | ------------------------------------ | ------------------------------------------- | ------------------------------------------- |
| Title, sort title, year, studio, genres, people, country  | Yes                                  | Yes                                         | Yes                                         |
| TMDB, IMDb and TVDB IDs                                   | Yes                                  | Yes                                         | Yes                                         |
| Folder, date added, release date, content rating          | Yes                                  | Yes                                         | Yes                                         |
| Critic rating                                             | Out of 10                            | Percentage, stored out of 10                | Percentage, stored out of 10                |
| Audience rating                                           | Audience rating                      | Community rating                            | Community rating                            |
| Labels                                                    | Labels                               | Tags                                        | Tags                                        |
| Resolution, codecs, languages, audio channels, HDR, Atmos | Yes; a show's from its episodes      | Yes; a show's from its episodes             | Yes; a show's from its episodes             |
| Plays, last played, unplayed, in progress, user rating    | Of the token's account               | No                                          | No                                          |
| Edition and number of versions                            | Movies                               | No                                          | No                                          |
| Seasons                                                   | Numbered seasons                     | Numbered seasons; missing episodes left out | Numbered seasons; missing episodes left out |
| Collections                                               | Each library's                       | Every BoxSet                                | Every BoxSet                                |
| TMDB ID of a collection                                   | No                                   | Yes                                         | Yes                                         |
| What an incremental sync counts as new                    | Added or updated since the last poll | Media added or changed since the last poll  | Media added or changed since the last poll  |

## Where titles' art and themes are kept

Overture saves a title's files once in its folder, under the names its servers
read. A show on both Plex and Jellyfin gets both `Season01.jpg` and
`poster.jpg` in each season folder.

| File or step                            | Plex                                                                      | Jellyfin                                                             | Emby                                                                 |
| --------------------------------------- | ------------------------------------------------------------------------- | -------------------------------------------------------------------- | -------------------------------------------------------------------- |
| Poster                                  | `poster.jpg`                                                              | `poster.jpg`                                                         | `poster.jpg`                                                         |
| Background                              | `background.jpg`                                                          | `background.jpg`                                                     | `background.jpg`                                                     |
| Season poster, in the season folder     | `Season01.jpg`                                                            | `poster.jpg`                                                         | `poster.jpg`                                                         |
| Specials poster, in the specials folder | `season-specials-poster.jpg`                                              | `season-specials-poster.jpg`                                         | `season-specials-poster.jpg`                                         |
| Theme                                   | `theme.mp3`                                                               | `theme.mp3`                                                          | `theme.mp3`                                                          |
| What the server shows                   | Its own copy of the file                                                  | The file itself                                                      | The file itself                                                      |
| Names that win over Overture's          | None                                                                      | `<video name>.jpg` over the poster, `fanart.jpg` over the background | `<video name>.jpg` over the poster, `fanart.jpg` over the background |
| To make the server show a change        | Unlock the changed fields, then refresh the title                         | Refresh the title                                                    | Refresh the title                                                    |
| Fields you locked yourself              | Stay locked, except the one being changed                                 | Not affected                                                         | Not affected                                                         |
| Backgrounds the server downloaded       | Kept; the local file is shown                                             | Removed when Overture writes one, since they would be shown first    | Removed when Overture writes one, since they would be shown first    |
| Art the server offers as candidates     | Its artwork list, the images it holds included                            | Its metadata providers' images                                       | Its metadata providers' images                                       |
| **Delete from the media server**, art   | Deletes the server's copy; its agent's art returns with the next refresh¹ | Deletes the image and the file it was read from                      | Deletes the image and the file it was read from                      |
| **Delete from the media server**, theme | Deletes the server's copy, and locks the field so it stays away           | Deletes the theme and its file                                       | Deletes the theme and its file                                       |

¹ Plex Media Server 1.43.0 or later; an older one refuses the deletion.

## Collections

| Subject                                    | Plex                                                                      | Jellyfin                                                    | Emby                                                   |
| ------------------------------------------ | ------------------------------------------------------------------------- | ----------------------------------------------------------- | ------------------------------------------------------ |
| Where a collection lives                   | In one library, holding movies or shows                                   | Outside the libraries, holding movies and shows             | Outside the libraries, holding movies and shows        |
| A collection across libraries              | One collection in each library, kept alike                                | One holding every library's members                         | One holding every library's members                    |
| Smart collections                          | Evaluated by Plex, with labels for conditions it has no filter for        | A regular collection of the members Overture evaluates      | A regular collection of the members Overture evaluates |
| Title                                      | Saved and locked                                                          | Saved and locked                                            | Saved and locked                                       |
| Summary                                    | Saved and locked; cleared and unlocked when empty                         | Saved and locked; cleared and unlocked when empty           | Saved and locked; cleared and unlocked when empty      |
| Sort title                                 | Saved and locked                                                          | Saved; there is no lock, and refreshes keep it²             | Saved and locked²                                      |
| Refreshes of a collection Overture makes   | Leave the locked fields                                                   | Off: the whole collection is locked as it is made³          | Off: the whole collection is locked as it is made³     |
| Order                                      | Any; [what Plex cannot sort by](collections.mdx#orders) is a custom order | Release date or title, ascending                            | Release date or title, ascending                       |
| Poster and background                      | Uploaded to each library's copy                                           | Uploaded to the BoxSet                                      | Uploaded to the BoxSet                                 |
| Poster of a collection without one         | Composed from its members                                                 | Chosen by the server                                        | Chosen by the server                                   |
| Theme                                      | Uploaded to each library's copy                                           | `theme.mp3` in the BoxSet's folder under `COLLECTIONS_PATH` | Not supported                                          |
| Collection mode                            | Default, hide, hide items or show items                                   | Not supported                                               | Not supported                                          |
| Visibility on Library recommended and Home | Supported, with the order of the Home rows                                | Not supported                                               | Not supported                                          |
| Filtering per user                         | Smart collections                                                         | Not supported                                               | Not supported                                          |
| Separators                                 | An empty collection                                                       | Not supported                                               | Not supported; Emby refuses an empty collection        |
| Member labels                              | Supported                                                                 | Not supported                                               | Not supported                                          |
| Adopting one made on the server            | Keeps its members, or a smart one's filter                                | Keeps its members                                           | Keeps its members                                      |

² Jellyfin has no lock for a sort title, and needs none: it keeps the one
Overture sets through every refresh. Emby works a new one out from the title at
each refresh unless the field is locked.

³ Otherwise the server would rename a new collection after the TMDB collection
its title resembles most. Members are not locked.

[Collection capabilities](collections.mdx) lists every criterion, order and set
per server.

## Audit

| Subject                  | Plex                                               | Jellyfin                            | Emby                                |
| ------------------------ | -------------------------------------------------- | ----------------------------------- | ----------------------------------- |
| Art                      | The images are compared by likeness                | The images are compared by likeness | The images are compared by likeness |
| Title themes             | The audio Plex serves is compared with the file's  | The file the server plays           | The file the server plays           |
| Collection themes        | The theme Plex holds is compared with the one sent | The file in the BoxSet's folder     | Not supported                       |
| **Fix** for a title      | Unlocks the field and refreshes                    | Refreshes                           | Refreshes                           |
| **Fix** for a collection | Uploads again                                      | Uploads again, or writes the theme  | Uploads again                       |

## Server features Overture leaves out

| Feature                                                 | Servers | Instead                       |
| ------------------------------------------------------- | ------- | ----------------------------- |
| Logos, banners, square art, disc art and episode stills | All     | Not managed                   |
| Music, photo and home video libraries                   | All     | Not listed                    |
| Playlists                                               | All     | Not managed                   |
| Filters on one episode's title, year, rating or plays   | Plex    | Criteria test the show        |
| Filters on duplicate, trashed or unmatched titles       | Plex    | Maintenance filters; use Plex |
