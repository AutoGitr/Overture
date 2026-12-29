---
sidebar_position: 1
title: Collections
description: Plex, Jellyfin and Emby collections built from criteria, lists and franchises, kept in sync by Overture.
---

# Collections

Overture builds collections from criteria, TMDB franchises and lists, MDBList
lists and people, or one per decade, genre or studio, and keeps them on your
servers. Collections made outside Overture stay untouched until you
[adopt](managing.md) them.

What they can test, sort and split by is in
[Collection capabilities](../../reference/collections.mdx), what each server
supports in the [media server comparison](../../reference/media-servers.md#collections),
and the keys lists and requests need in
[External services](../../reference/external-services.md).

## The collection sidebar

The icon beside Movies and Shows opens collections, movies and shows together.
Click it again to switch between **Groups** (collections inside their groups)
and **Collections** (one list). **Holds** filters by movies, shows or both;
**Made as** by **One collection** or **One per value** (a set). A sparkle marks
smart collections. **Unmanaged** lists the collections Overture does not
manage.

## The Configure page

![A collection's Configure page, open at its criteria](../../images/collection-configure-light.webp#gh-light-mode-only)
![A collection's Configure page, open at its criteria](../../images/collection-configure-dark.webp#gh-dark-mode-only)

**Create** opens the Configure page for **One collection** or **One per
value** (a [collection set](sets.md)). Its sections:

1. **Setup**: libraries, title and group; for a set, what it splits by and its
   title template, where `{value}s` turns 1990 into 1990s. A title another
   collection in the same library has is refused. A collection can span
   libraries of movies, shows or both; see
   [Collections across libraries](across-libraries.md).
2. **Content**: the [criteria](criteria.md), one box per library, with
   **Preview members**. A set chooses its values and shared conditions, with
   **Preview collections**.
3. **Members**: a saved collection's members, and **Missing**: titles its lists
   hold that the library lacks, which **Request** sends to Radarr or Sonarr.
4. **Settings**: sort and limit, **Sync mode** (**Sync** removes members that
   stop matching, **Append** keeps them), minimum, [art and
   themes](art-and-themes.md), requests, labels and tags, Plex display
   options, sort title and summary templates, and the TMDB collection ID.
   **Filtering**, for Plex smart collections only, evaluates filters such as
   Unplayed per user.
5. **Active dates**: when the collection is on the server each year, which may
   cross New Year, and whether it leaves the server when inactive. Without
   dates it takes its group's, else it is on all year.

## Saving and syncing

**Save** stores the collection in Overture only. **Sync** under
[Operations](../operations.md) is the only thing that changes the servers.
**Save and Sync** saves and opens Sync with just this collection chosen; **Run
now** then creates or updates it, picks art and themes, tags members and
requests missing titles.

A collection's page names each server that lacks something you chose, such as
**Jellyfin unsynced**, and its settings say why: what changed since that
server's last sync, or what the server refused. Changing a default of its
group or of all collections counts too, on exactly the servers it changes
something for. **Not confirmed** marks a server Overture cannot be sure of,
such as one not synced since an upgrade; its next sync settles it.

## Templates

Summary templates take `{title}`, `{group}`, `{start_date}`, `{end_date}`,
`{summary}` (the server's) and `{source_summary}`: the first source
description available, such as a TMDB franchise overview, a list description
or a person's biography. Without a template a collection keeps its own summary
or takes its list's description.

Sort titles drop a leading "The", "A" or "An", as Plex does.

## What Overture writes to the server

Every sync writes a managed collection's title, sort title and summary, the
same on every server, and keeps the servers' own refreshes from replacing
them; how is in the
[media server comparison](../../reference/media-servers.md#collections).

## Minimum members and active dates

**Minimum members** and **When inactive** only decide whether a collection is
on the server. **Remove from server** removes the server copy; a later sync
puts it back. Overture keeps every managed collection until you delete it, and
recreates one deleted on the server. A server that refuses a sync is logged
and named on that collection's page; the others sync as usual.

## Pages in this section

- [Criteria](criteria.md): conditions, lists, TMDB facts and Plex smart
  collections.
- [Collection sets](sets.md): one collection per value.
- [Groups](groups.md): shared defaults and separators.
- [Collections across libraries](across-libraries.md).
- [Art and themes](art-and-themes.md): automatic, generated and OvertureDB art.
- [Managing collections](managing.md): adopt, orphan, delete, requests and
  tags.
