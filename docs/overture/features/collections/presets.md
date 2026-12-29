---
sidebar_position: 8
title: Presets, import and export
description: Starting collections from OvertureDB's presets, and moving collections between installs.
---

# Presets, import and export

## Starting from a preset

**Create** opens a new collection whose **Setup** starts with **Presets**:
every collection and set OvertureDB publishes, such as Holidays, Decades,
Franchises and TMDB charts, by category. Choosing one fills in the form;
untick libraries or change anything, then **Save**. The result is an ordinary
collection or set.

Choose several and **Add** saves them all at once; one that cannot be saved,
such as a title a library already has, is named and skipped, and nothing of it
is saved. A collection whose art cannot be fetched is saved without it, and
Overture says why.

A preset for shows cannot be chosen while you have no show library, and the
same goes for movies. Overture names anything a preset needs that is not set
up, such as `TMDB_READ_ACCESS_TOKEN`, and hides presets that need a newer
Overture.

A preset defines what its collections are: criteria, titles, order, minimum,
active dates and whether they are smart (wherever Plex can test everything
itself). Display, art, themes, requests and labels follow your defaults. A
preset can give its group defaults, such as Holidays' active dates, which fill
only the group settings left at **Default**.

## When OvertureDB changes a preset

Overture remembers each collection's preset. When OvertureDB changes it,
**Setup** says what changed:

- **Take changes** applies just those parts; your other edits, and a set's
  libraries, stay.
- **Keep mine** leaves it as it is.

If OvertureDB drops the preset, **Stop tracking** forgets it.

## Exporting and importing

**Export**, on a group's or collection's page, or **Export as a file** in the
collection operations, saves collections as a file. A group brings its set and
its other collections. The file names media types rather than libraries, so
**Load file** beside **Presets** on another install lists its contents under
**From file**, used like presets. Load a file with an Overture version that
writes its format.

Like a preset, a file holds only what each collection is; inherited settings,
display, art, themes, requests and labels are left to the install that loads
it:

```json
{
  "title": "Christmas",
  "collection_group": "Holidays",
  "active_start_mmdd": "12-01",
  "active_end_mmdd": "12-26",
  "criteria": {
    "movie": {
      "conditions": [
        { "kind": "field", "field": "tmdb_keyword", "operator": "is", "value": "christmas" }
      ]
    }
  }
}
```

Export leaves out, saying why, collections that test folders or collection
IDs, those that use a library that is gone, those whose libraries of one media
type have different criteria, those a set makes, and uploaded or generated art.
It warns about label conditions another install may lack.

## Contributing a preset

The GitHub badge on a group's page or a collection's **Configure** tab opens
OvertureDB's preset form filled in with the exported file (or asks you to
attach it when it is too long for a link). For a collection made from a
preset, the tooltip names the preset's ID, so the issue changes it instead of
adding one. See [Presets](/overturedb/contributing/presets).
