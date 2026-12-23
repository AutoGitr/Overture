---
sidebar_position: 3
title: Collection sets
description: One collection per decade, genre, studio, person or any other value.
---

# Collection sets

A **collection set** makes one collection per value in its libraries, such as
one per decade, genre, studio or director.
[Collection capabilities](../../reference/collections.mdx#collection-sets) lists
everything a set can split by.

A **custom** set lists its collections, each with its own criteria, such as A
to Z or Based on a book. Each collection has criteria per media type; untick
**Makes a collection of movies** or **shows** to leave one out.

## Choosing values

![A set that makes one collection per genre on two servers](../../images/collection-set-light.webp#gh-light-mode-only)
![A set that makes one collection per genre on two servers](../../images/collection-set-dark.webp#gh-dark-mode-only)

Keep the most common values, include or skip values, strip text from names,
and rename or merge values. The title template names each collection;
`{value}s` turns 1990 into 1990s.

Changing **Split by** updates the title template and group name. The set
decides **Collection type** for all its collections. Switching to smart drops a
custom order, which Plex cannot keep for smart collections.

Creating a set warns when another set splits the same libraries alike or the
group already holds collections; the preview names values whose title another
collection has.

## How a set behaves

Edit a set on its group's page. Saving makes or updates its collections in
Overture at once; a sync puts them on the server, and after the first sync the
set runs on its schedule. When it cannot run as you save, such as while TMDB is
down, its settings are saved and the next sync runs it.

A franchise set skips a franchise another collection already is. A universe
that gathers several franchises is none of them, so the Franchises and
Universes presets work side by side.

A collection whose value the set no longer selects leaves the server and stays
in Overture until the value returns. A set's collections leave only with the
set, so they cannot be deleted or orphaned on their own. Across libraries, a
set offers only what all of them share; see
[Collections across libraries](across-libraries.md).
