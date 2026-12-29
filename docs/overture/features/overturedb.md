---
sidebar_position: 7
title: OvertureDB
description: Using the community catalog in Overture, browsing it, and contributing back.
---

# OvertureDB in Overture

[OvertureDB](/overturedb) is a community catalog of hand-picked artwork and
themes, including imported ThemerrDB themes. It is on by default: Overture
downloads it on first start and keeps it current. Images and audio still come
from the sources the catalog links. Its switches are under
[Settings → OvertureDB](settings.md#overturedb).

A title takes the entry its TMDB ID names, else its TVDB ID, else its IMDb ID.
When the IDs disagree, such as a server giving a title another film's IMDb ID,
the library flags the mismatch and the title takes nothing from that entry.

## Browsing the catalog

Flip the switch beside the logo to browse the whole catalog, including titles
and movie collections outside your library. Filter by art, season posters,
theme source, drafts or library membership. Catalog links use TMDB, TVDB or
IMDb IDs, such as `/overturedb/shows/tvdb-81189`.

Each collection has an individual, a matte and an overlay poster; **Poster
style** in the filters picks which one the list shows and the poster tab edits.

Images here always come from the catalog, with drafts on top. Where your
library holds the same choice on disk, the local file is shown instead. The
Overture icon opens the matching library item.

## Drafts

Choices made in this view are local drafts: they change neither your library
nor its files. Before a draft exists, candidates come from TMDB; after, the
catalog's own art is offered too. **Discard draft** restores the entry. **No
theme** drafts that a title has no theme music.

## Contributing

Filter **OvertureDB Status** by **Incomplete** to find gaps, then:

- The GitHub badge on a title, collection or draft opens its GitHub form filled
  in, and its tooltip says what the form still needs.
- **OvertureDB → Export selections** packs drafts, library selections and
  matched collection themes into a ZIP for a
  [bulk contribution](https://github.com/AutoGitr/OvertureDB/issues/new?template=bulk.yml),
  then offers to discard the exported drafts.

Overture checks formats, dimensions and links against the catalog rules and
leaves out what fails, saying why: themes outside 20 seconds to 10 minutes,
and uploads, since the catalog takes public links only. A collection poster is
contributed as the
[style it was chosen as](collections/art-and-themes.md#which-style-a-chosen-poster-is).

A maintainer reviews each issue before it joins the catalog. See
[Contribute to OvertureDB](/overturedb/contributing).
