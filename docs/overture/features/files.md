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

The [media server comparison](../reference/media-servers.md#where-titles-art-and-themes-are-kept)
lists every file name, and how each server is made to show a change.
Collection art and themes go to the servers instead, as
[its collections table](../reference/media-servers.md#collections) shows.

Jellyfin and Emby prefer some names over Overture's, such as `fanart.jpg` over
`background.jpg`. Rename or delete such files with **Renamer** (see
[Operations](operations.md#renamer)), and stop the servers saving them (see
[server settings](../install/server-settings.mdx)).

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
