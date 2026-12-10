---
sidebar_position: 5
title: Collections across libraries
description: One collection spanning several libraries, and what each server holds.
---

# Collections across libraries

Choose several libraries in Setup to make one collection with its own criteria
per library. The libraries may be on any of your
[media servers](../../install/media-servers.mdx#several-servers); each server
gets its own copy:

| Server         | On the server                                                                                                                  |
| -------------- | ------------------------------------------------------------------------------------------------------------------------------ |
| Jellyfin, Emby | One collection holding every library's members, movies and shows together                                                      |
| Plex           | One collection per library, since Plex keeps a collection in one library; all get the same title, summary, sort, art and theme |

Settings, group, art and theme belong to the whole collection. **Limit**
applies per library, **Minimum members** to the whole. A smart collection is
smart on Plex and a regular one on Jellyfin and Emby, evaluated by Overture.
Plex display options apply to Plex copies only.

A library with no members gets no copy until it has some, and a library taken
out of the collection loses its copy at the next sync. Orphaning a Plex
collection keeps its first copy; the next sync lists the others as unmanaged.

## When libraries change

When a library disappears and a sync finds its titles in another, collections,
sets and schedules move to it, as after
[replacing a server](../../install/media-servers.mdx#add-remove-or-replace-a-server).
A collection missing from a server takes over an unmanaged collection with the
same title there instead of making a second one.
