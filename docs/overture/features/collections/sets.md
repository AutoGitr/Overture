---
sidebar_position: 3
title: Collection sets
description: One collection per decade, genre, studio, person or any other value.
---

# Collection sets

A **collection set** creates one collection per value in its libraries: each
decade, year, genre, studio, network, country, origin country, original
language, streaming service, content rating, resolution, edition, label,
actor, director, writer, producer, production company, TMDB keyword, show
status or TMDB franchise; on Plex smart sets also each audio or subtitle
language, video or audio codec and audio channel layout.

A **custom** set lists its collections, each with its own criteria, such as A
to Z or Based on a book. A collection has criteria for each media type the
set's libraries hold, under **Makes a collection of movies** or **shows**;
untick one and the set makes that collection only of the other, as a universe
of TMDB franchises makes its collection only of movies.

## Choosing values

Sets can keep the most common values, include or skip values, remove text from
names, and rename or merge values. The title template names each collection,
where `{value}s` turns 1990 into 1990s.

Changing **Split by** switches the title template, the group's name and, when
Plex alone can count the new values, **Collection type** to **Smart**. A smart
set can split by anything Overture can count, testing by label what Plex cannot.

A set decides the type of every collection it makes: on one of those
collections **Collection type** shows the set's choice and is changed on the
set, as its criteria are. Switching a set to smart drops a custom order, which
Plex cannot keep for smart collections, as it does for a single collection.

Creating a set refuses a group that already is one and warns when another set
splits the same libraries alike or the group already holds collections; the
set preview names values whose title another collection already has.

## How a set behaves

A set's collections take their criteria and titles from the set; edit it on
its group's page, which saving a new set opens. Saving a set makes or updates
its collections in Overture at once, as saving a collection does, so they are
listed in its group right away; a sync puts them on the server. A set runs on
its schedule once it has been synced.

A franchise set skips a TMDB franchise that a collection outside its group
already is: one whose criteria select that franchise alone, or whose TMDB
collection is set to it in its settings. A collection that gathers several
franchises, such as a universe, is none of them, so the Franchises and
Universes presets work side by side: Star Wars Universe holds every Star Wars
franchise, and each franchise keeps its own collection too.

A collection whose value the set no longer selects, or the library no longer
holds, leaves the server and stays in Overture until the set selects its value
again. A collection its group's set made leaves only with its set, so it
offers neither delete nor orphan.

A set makes one collection per value across its libraries, offering the
fields and dimensions all of them share; see
[Collections across libraries](across-libraries.md).
