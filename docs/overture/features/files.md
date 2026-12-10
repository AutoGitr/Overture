---
sidebar_position: 6
title: Files
description: Where Overture writes artwork and themes, and what it names them.
---

# Files

Overture writes each file under the name every server holding the title reads,
in the folders the servers report, translated by each server's
[path map](../install/media-servers.mdx#path-maps). Images are `.jpg`, `.jpeg`
or `.png`; saving one format removes the others for that slot.

In media folders Overture only ever writes, renames or deletes images and theme
MP3s, and before it renames or deletes a file it checks the file's contents
are one. It never creates, renames or removes a folder there, and video,
subtitles and everything else are never touched.

| File                                    | Plex                         | Jellyfin and Emby            |
| --------------------------------------- | ---------------------------- | ---------------------------- |
| Poster                                  | `poster.jpg`                 | `poster.jpg`                 |
| Background                              | `background.jpg`             | `background.jpg`             |
| Season poster, in the season folder     | `Season01.jpg`               | `poster.jpg`                 |
| Specials poster, in the specials folder | `season-specials-poster.jpg` | `season-specials-poster.jpg` |
| Theme song                              | `theme.mp3`                  | `theme.mp3`                  |

A show on both Plex and Jellyfin gets both `Season01.jpg` and `poster.jpg` in
each season folder.

## Where each asset goes, and how each server takes it

After a change, Overture asks every server holding the title or collection to
pick it up.

| Asset                            | Plex                                                        | Jellyfin and Emby                                                                          |
| -------------------------------- | ----------------------------------------------------------- | ------------------------------------------------------------------------------------------ |
| Title poster and background      | File in the title's folder; field unlocked, title refreshed | File in the title's folder; downloaded backgrounds removed first, title refreshed          |
| Season poster                    | File in the season folder; show refreshed                   | File in the season folder; show refreshed                                                  |
| Title theme                      | File in the title's folder; title refreshed                 | File in the title's folder; title refreshed                                                |
| Collection poster and background | Uploaded to each library's copy                             | Uploaded to the BoxSet                                                                     |
| Collection theme                 | Uploaded to each library's copy                             | Jellyfin: `theme.mp3` in the BoxSet's folder under `COLLECTIONS_PATH`. Emby: not supported |

Plex reads local files only for unlocked fields. Overture unlocks just the
fields it changes, so anything you locked stays.

Jellyfin and Emby prefer some names over Overture's: a poster named after the
video (`Movie (2000).jpg`) beats `poster.jpg`, and `fanart.jpg` beats
`background.jpg`. Rename or delete such files with **Renamer** (see
[Operations](operations.md#renamer)), and stop the servers saving them (see
[server settings](../install/server-settings.mdx)).

Downloads run in two queues, art and themes, sized by `ART_DOWNLOAD_WORKERS`
and `THEME_DOWNLOAD_WORKERS`.

## The config directory

Overture keeps its own state in the config directory (`/config` in Docker,
`/var/lib/overture` for the service):

| Path          | Contents                                                                            |
| ------------- | ----------------------------------------------------------------------------------- |
| `overture.db` | The database: library, choices, collections, schedules and settings                 |
| `backups/`    | Database backups; see [Backup and restore](../administration/backup-and-restore.md) |
| `uploads/`    | The images you uploaded; never deleted by Overture                                  |
| `cache/`      | Copies of other images and thumbnails; safe to delete                               |

Back up `uploads/` with the database: the cache can be rebuilt, an upload
cannot.
