---
sidebar_position: 1
title: First steps
description: What to do after the first start.
---

# First steps

1. Run a full **Sync** to import movies, shows and your server's collections,
   and sync the collections Overture manages.
2. Open an item to compare artwork and preview themes, with
   [OvertureDB](overturedb.md)'s picks beside your server's. Saving a choice
   downloads it.
3. Work through items by hand, run **Assets** in bulk, or schedule Sync and
   Assets. See [Operations](operations.md).

## The library

The sidebar has search, sorting and filters. An art slot is complete when a
choice is saved and its file exists; a show also needs a poster for every
season with videos. A title shows its local art, else what its lead server
showed at the last sync.

### TMDB search

With `TMDB_READ_ACCESS_TOKEN` set, switch the search field to a **TMDB** mode
to find titles outside your library: **Title or ID**, a **Person**'s titles, a
**Company**'s or **Keyword**'s most popular titles, or a public **List**. Each
takes a name, TMDB ID or TMDB link (a list only an ID or link). Choices for
these titles download when a sync finds their folders.

### Filters

Filter sections collapse and remember their state. Beyond the obvious ones:

- **Collection** shows only one collection's titles.
- **Art resolution** and **Art source** look at any slot or one; for shows
  they include season posters, judged by the narrowest.
- **Season posters complete** lists shows with every season poster saved.
- With OvertureDB on, **OvertureDB poster**, **background**, **season
  posters** and **theme** list titles whose choice matches or differs from the
  catalog's. A title the catalog lacks is in neither.

### Custom filters

**Custom filter**, under Libraries, keeps filters of your own: like smart
collections that only filter the list. Choose **New**, name it, and add
conditions on anything Overture knows: the metadata collection
[criteria](collections/criteria.md#values) test, plus each title's library
status (monitoring, art and theme status and source, resolution, aspect ratio,
theme length, metadata issues and OvertureDB coverage). Conditions match
**all** or **any**, groups nest, and **is not** and **does not contain**
exclude.

Saved filters live on the server, so every browser sees them, and are offered
for movies, shows or both, wherever their conditions apply. **Add saved
filter...** adds one to any criteria, a collection's included.

## Keyboard shortcuts

| Keys                                     | Does                                          |
| ---------------------------------------- | --------------------------------------------- |
| `/`, `Ctrl+K` or `Cmd+K`                 | Focus the sidebar search                      |
| `ArrowLeft`, `ArrowRight`, `Home`, `End` | Switch between the focused detail or art tabs |
| `Escape`                                 | Close the open header menu                    |

## Install as an app

Open Overture in Chrome, Edge or Safari and choose **Install** in the address
bar (iOS: **Share → Add to Home Screen**). Browsers offer this only over HTTPS
or on `localhost`; see [Reverse proxy](../install/reverse-proxy.md).

![A movie open in Overture on a phone](../images/app-phone-light.webp#gh-light-mode-only)
![A movie open in Overture on a phone](../images/app-phone-dark.webp#gh-dark-mode-only)

## Statistics

Statistics count what Overture keeps: a title on several servers is one title,
while the same film in two folders, such as a 4K and an HD copy, is two.
Storage includes the image cache and uploads. Coverage includes collection
art and themes.

A title's poster opens it on the lead server; each other server holding it
gets its own link beside the TMDB, TVDB and IMDb links.

## Database record

Every item and collection has a record view listing its stored columns and
those of its rows, such as seasons, assets and server copies. The same data is
available through the [REST API](api.md).
