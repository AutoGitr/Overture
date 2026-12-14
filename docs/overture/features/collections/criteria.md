---
sidebar_position: 2
title: Criteria
description: Conditions, lists and TMDB facts, and who evaluates them.
---

# Criteria

**Criteria** decide a collection's members. A condition tests metadata, such
as Genre is Action, Date added in the last 30 days, or a TMDB, TVDB or IMDb
ID; or a list, under **Lists & tags**: a TMDB franchise, list, chart, title
list or person's credits, an MDBList list, or a Radarr or Sonarr tag.
Conditions sit in groups matching **all** or **any**, and groups nest. Each
condition or group can be duplicated, or copied into other criteria that offer
the same field; TMDB title IDs and charts paste only within one media type.

![Criteria with a nested group, for a Plex and a Jellyfin library](../../images/collection-criteria-light.webp#gh-light-mode-only)
![Criteria with a nested group, for a Plex and a Jellyfin library](../../images/collection-criteria-dark.webp#gh-dark-mode-only)

## What you can test

![The list of criteria, open on a condition](../../images/collection-criteria-fields-light.webp#gh-light-mode-only)
![The list of criteria, open on a condition](../../images/collection-criteria-fields-dark.webp#gh-dark-mode-only)

| About             | Criteria                                                                                                                                                                                                                 |
| ----------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Title             | Title, Year, Decade, Release date, Genre, Country, Studio, Content rating, Folder, TMDB ID, TVDB ID, IMDb ID; movies: Duration; Plex movies: Edition, Versions; Plex: Label, Minimum age (smart); Jellyfin and Emby: Tag |
| People            | Actor; movies: Director, Writer, Producer                                                                                                                                                                                |
| Ratings           | Critic rating, Audience rating, TMDB rating, TMDB votes; Plex: User rating                                                                                                                                               |
| Video and audio   | Resolution, HDR, HDR10+, Dolby Vision, Dolby Atmos, Video codec, Audio codec, Audio channels, Audio language, Subtitle codec, Subtitle language; movies, and shows in Plex smart collections: File size, Bitrate         |
| TMDB facts        | Original language, Origin country, TMDB keyword, Production company, Streaming on; shows: Network, Show status, Last aired                                                                                               |
| Library and plays | Date added, Collection, In a collection; Plex: Unplayed, In progress, Last played; Plex movies: Plays; Plex shows (smart): Episode added, Episode last played                                                            |
| Lists & tags      | MDBList, TMDB chart, TMDB list, TMDB person, TMDB title list; movies: TMDB franchise, Radarr tags; shows: Sonarr tags                                                                                                    |

## Values

Fixed values, such as Show status, are picked from a list. Other values are
typed, with the library's values suggested as you type, most common first. A
TMDB keyword also suggests keywords TMDB knows. A TMDB person or franchise is
searched by name or entered by ID.

![Directors in the library suggested while typing, with how many titles each has](../../images/collection-criteria-suggestions-light.webp#gh-light-mode-only)
![Directors in the library suggested while typing, with how many titles each has](../../images/collection-criteria-suggestions-dark.webp#gh-dark-mode-only)

![Searching TMDB for a person by name, and choosing which credits count](../../images/collection-criteria-person-light.webp#gh-light-mode-only)
![Searching TMDB for a person by name, and choosing which credits count](../../images/collection-criteria-person-dark.webp#gh-dark-mode-only)

- **Resolution** matches any version of a movie or episode of a show, as Plex
  does.
- Plex smart collections cannot test **Resolution** with **is not**, nor, for
  shows, **HDR** or **In progress**, which Plex tests on any one episode; a
  regular collection can.
- Radarr tags and TMDB franchises are for movies, Sonarr tags for shows.
- TMDB lists take IDs or links; TMDB title lists and MDBList lists can also be
  searched by name with their keys set.
- MDBList franchise and official-list URLs are refused, since MDBList's API
  serves neither.
- A failed list lookup keeps the existing members.

## TMDB facts

With `TMDB_READ_ACCESS_TOKEN`, a full Sync stores each title's TMDB facts,
refreshed weekly: original language, origin country, rating and votes,
keywords, production companies, streaming services in your region, and for
shows network, status and last air date. Missing IMDb and TVDB IDs are filled
in too.

## Collection and In a collection

**Collection** tests whether a chosen collection holds a title, and follows it
through renames. **In a collection** tests whether any other listed collection
holds it, so **In a collection is false** makes a catch-all. A collection never
counts itself.

## Regular and smart collections on Plex

On Plex, **Collection type** chooses who evaluates the criteria:

- **Regular**: Overture, on each sync, from stored metadata, stream details,
  TMDB facts and lists.
- **Smart**: Plex, kept current with every Plex filter, including each user's
  play state.

The editor suggests the type the criteria need. Jellyfin and Emby have no
smart collections, so there a smart collection is a regular one.

Conditions Plex cannot filter by, such as lists and TMDB facts, label the
matching items (for example `overture:field:original_language:is:ja`) so the
smart collection filters on the label; labels refresh on each sync. A show's
**Network** comes from TMDB on both kinds.

Stream details (audio and subtitle language, codecs, audio layout, HDR, Dolby
Vision, HDR10+, Dolby Atmos, and a movie's file size and bitrate) are synced
from every server. Only Plex smart collections test a show's file size and
bitrate per episode, play state, **Episode added** and **Episode last
played**, and sort by **Latest episode added** or **Unplayed episodes**.

**In the last** counts days back from the moment of testing, as Plex does.
Plex cannot match an apostrophe exactly, so in a smart collection **is**
matches text that starts and ends with the value.

Imported smart collections keep their Plex filter until you choose **Replace
the Plex filter with these criteria**.
