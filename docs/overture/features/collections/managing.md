---
sidebar_position: 7
title: Managing collections
description: Adopting, orphaning and deleting collections, requesting missing titles, and tagging members.
---

# Managing collections

## Unmanaged collections

Collections made outside Overture are listed under **Unmanaged**, and Overture
changes nothing about them until you **Adopt** one into a group (or many, with
**Adopt unmanaged** in Collection operations).

Adopting keeps what a collection holds: a regular collection keeps its members,
or follows their TMDB franchise when they all share one; a Plex smart
collection keeps its filter when every condition has an equivalent, and
otherwise Overture lists the ones it cannot read.

**Orphan** is the reverse: Overture forgets the collection's criteria, group
and schedule, and the server keeps it as it is.

## Deleting

Deleting asks where:

- **From the media server only** keeps the configuration; a sync recreates
  the collection.
- **From Overture and the media server** removes both.
- **Orphan** keeps it on the server, unmanaged.

A set's collections leave only with their set. Unmanaged collections and media
files are never deleted.

## Missing titles and requests

A saved collection's **Missing** lists titles its lists hold that the library
lacks; **Request** sends them to Radarr or Sonarr, with the quality profile and
search set under **Settings → Collections → Radarr / Sonarr**. Requested titles
are tagged `overture`.

Each title goes to the root folder where Radarr or Sonarr already keep most of
its library's titles, so libraries in different root folders each get their
own. Until Radarr or Sonarr hold at least one of a library's titles, its
requests fail and ask you to add one there first.

## Member tags and labels

A **member tag** goes on each member in Radarr or Sonarr, in lowercase letters,
digits and dashes (`{title}` gives `star-wars-collection`), and comes off
titles that leave.

On Plex, a **Member label** labels each member on the server, and comes off
titles that leave.

Collections whose tags or labels come out the same share them, so `{group}`
marks the members of the whole group.

Overture's own
`overture:` labels carry conditions Plex cannot filter by; see
[Criteria](criteria.md#regular-and-smart-collections-on-plex).

## Bulk operations

**Collection operations** in the sidebar act on the filtered managed
collections: assign a group, set the sort or visibility, adopt, orphan,
delete, remove art or themes, export, and run Assets on **Current sidebar
items**.
