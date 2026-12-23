---
sidebar_position: 5
title: Collections across libraries
description: One collection spanning several libraries, and what each server holds.
---

# Collections across libraries

Choose several libraries in Setup to make one collection with its own criteria
per library. The libraries may be on any of your
[media servers](../../install/media-servers.mdx#several-servers); each server
gets its own copy. Jellyfin and Emby hold one collection of every library's
members; Plex keeps a collection in one library, so it holds one per library,
all alike.

Settings, group, art and theme belong to the whole collection. **Limit**
applies per library, **Minimum members** to the whole. What a server cannot
keep, such as a smart collection or an order, gives way on that server only;
see the [media server comparison](../../reference/media-servers.md#collections).

A library with no members gets no copy until it has some, and a library taken
out of the collection loses its copy at the next sync. Orphaning a Plex
collection keeps its first copy; the next sync lists the others as unmanaged.

## When libraries change

When a library disappears and a sync finds its titles in another, collections,
sets and schedules move to it, as after
[replacing a server](../../install/media-servers.mdx#add-remove-or-replace-a-server).
While a server is out of `MEDIA_SERVERS`, its copy of a collection stays as it
is, and the collection keeps syncing, and can be edited or deleted, on the
others.

A collection missing from a server takes over an unmanaged collection with the
same title there instead of making a second one.
