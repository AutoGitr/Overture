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

[Collection capabilities](../../reference/collections.mdx) lists every
criterion and list, its operators, and the servers and media types it works on.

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
- TMDB lists take IDs or links; TMDB title lists and MDBList lists can also be
  searched by name with their keys set.
- A failed list lookup keeps the existing members.

[External services](../../reference/external-services.md#lists-and-metadata)
has the limits of each list, and the facts Sync stores from TMDB.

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
smart collection filters on the label; labels refresh on each sync.

**In the last** counts days back from the moment of testing, as Plex does.
Plex cannot match an apostrophe exactly, so in a smart collection **is**
matches text that starts and ends with the value.

Imported smart collections keep their Plex filter until you choose **Replace
the Plex filter with these criteria**.
