---
sidebar_position: 2
title: Criteria
description: Conditions, lists and TMDB facts, and who evaluates them.
---

# Criteria

**Criteria** decide a collection's members. A condition tests item metadata,
such as Genre is Action, Date added in the last 30 days or a TMDB, TVDB or IMDb
ID, or a list, offered under **Lists & tags**: a TMDB franchise, list, chart,
title list or person's credits, MDBList lists, or Radarr and Sonarr tags.
Conditions sit in groups that match **all** or **any** of them, and groups
nest.

## Values

A field with a fixed set of values, such as Show status, offers them in a
list. Any other value is typed, and the values the library holds are listed
as you type, most common first, to pick with the mouse or the arrow keys and
Enter; a TMDB keyword also lists the keywords TMDB knows, so one no title has
yet can be used too. A collection is picked by its title, and only a listed
one is kept.

**Resolution** holds each resolution a title comes in: every version of a
movie, and every episode of a show, so **Resolution is 4K** matches a show
with any 4K episode, as Plex does. A TMDB person or franchise is one field: type a name and
search, then pick a result, whose ID takes its place, or type the ID.

Radarr tags and TMDB franchises are offered for movie collections only, Sonarr
tags for show collections only. TMDB title lists take IDs or links without any
key, and with `TMDB_READ_ACCESS_TOKEN` can be searched by name, as MDBList lists can
with `MDBLIST_API_KEY`; each result picked is added to the condition. TMDB has
no list search, so TMDB lists take IDs or links. TMDB list and title
conditions take TMDB links as well as IDs.

MDBList conditions refuse franchise and official-list URLs
(`mdblist.com/franchises/...`, `mdblist.com/lists/official/...`) and say what
to use instead, since MDBList's API serves neither.

Listing the titles a collection's lists hold that its libraries lack needs
`TMDB_READ_ACCESS_TOKEN`. Failed list lookups keep existing members.

## TMDB facts

With `TMDB_READ_ACCESS_TOKEN`, a full Sync also stores what TMDB says about each title,
read again weekly: original language, origin country, TMDB rating and votes,
keywords, production companies, streaming services in the TMDB region, and for
shows their network, status and last air date. The same request fills in IMDb
and TVDB IDs the media server does not name. An incremental poll reads them
for the titles it adds.

## Copy and paste

Each condition and group can be duplicated, or copied and pasted into any
criteria that can test it: those of another library, collection or set, as
long as they offer its field and operator or its list. TMDB title IDs and
charts paste only into criteria of the same media type, since a movie's ID
names another show.

## Collection and In a collection

**Collection** tests whether a chosen collection holds a title. You choose the
collection by its title, and the condition keeps following it when it is
renamed. A collection that holds none of the library's titles is shown as
**Collection #ID (holds no title)**; choose another or remove the condition.

**In a collection** tests whether another collection Overture lists holds a
title, so **In a collection is false** makes a catch-all collection of
everything no other collection holds. A collection never counts itself, so a
catch-all keeps what it caught on its next sync, and **Preview members** of a
saved collection leaves it out too.

## Regular and smart collections on Plex

On Plex, **Collection type** chooses who evaluates the criteria:

- **Regular**, which Overture evaluates on each sync from the metadata, local
  stream details, TMDB facts and lists it stored.
- **Smart**, a Plex smart collection Plex keeps current with every Plex filter,
  including play state for each user.

Plex cannot match text holding an apostrophe exactly, such as the title
_'Allo 'Allo!_, so in a smart collection **is** matches a text that starts and
ends with it, and **is not** leaves out every text containing it.

Conditions Plex has no filter for, such as lists and tags, label the items they
match, such as `overture:tmdb_person:5292:actor`, so Plex can filter on the
labels. Fields Plex has no filter for, such as TMDB facts, original language
or folder, work the same way: Overture labels the items that match the
condition, such as `overture:field:original_language:is:ja`, and refreshes the
labels on each sync. A show's **Network** is a TMDB fact too, so a smart
collection tests TMDB's networks through a label rather than Plex's own,
whose names differ, and both kinds select the same shows.

Stream metadata (**Audio language**, **Subtitle language**, **Video codec**,
**Audio codec**, **Subtitle codec**, **Audio layout**, **HDR**, **Dolby Vision**,
**HDR10+**, **Dolby Atmos**, and for movies **File size (GB)** and
**Bitrate (Mbps)**) is synced from Plex, Jellyfin and Emby so regular collections
evaluate it across every server.

A few fields remain exclusive to Plex smart collections: show-level **File size
(GB)** and **Bitrate (Mbps)** (tested per episode), play-state filters, and for
shows **Episode added** and **Episode last played**, such as shows with an
episode added in the last 14 days. Smart show collections can also be ordered by
**Latest episode added** and **Unplayed episodes**.

**In the last** and **not in the last** count days back from the moment a
condition is tested, as Plex does, so a title added 365 days and an hour ago
is not in the last 365 days.

As the criteria are edited, the editor suggests the type that suits them:
Smart when Plex filters every condition natively, or when a filter only Plex
has needs it, and Regular when lists, tags, TMDB facts, an operator Plex lacks
or a custom order need it.

Jellyfin and Emby have no smart collections, so the choice is shown only when
the collection holds a Plex library, and applies to its Plex libraries alone.
In its Jellyfin and Emby libraries a smart collection stays regular, and their
criteria offer the fields Overture evaluates.

Imported Plex smart collections keep their Plex filter until you choose
**Replace the Plex filter with these criteria**.
