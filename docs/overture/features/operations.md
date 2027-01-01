---
sidebar_position: 5
title: Operations
description: Sync, Assets, Renamer and Audit, by hand or on a schedule.
---

# Operations

Operations work in bulk on the libraries, folders and collections you tick.
They run in the background, so you can close the browser. **Stop** keeps what
has finished.

| Operation | What it does                                                                                                     |
| --------- | ---------------------------------------------------------------------------------------------------------------- |
| Sync      | Imports titles, folders, seasons and the art and themes already on disk, and syncs managed collections.          |
| Assets    | Fills art and themes from the sources you choose, in your order.                                                 |
| Renamer   | Finds asset files with nonstandard names, such as `folder.jpg`, and renames or deletes the ones you tick.        |
| Audit     | Compares local files, and optionally collection art and themes, with what each server shows, and fixes the gaps. |

One operation runs at a time; the others, including scheduled runs, wait their
turn. Downloads you start by hand run beside any of them. A greyed-out button
says why it cannot start.

A run you start keeps its results on screen until **Clear results** or the
next run. A scheduled run leaves none; its schedule's **Last run** sums it up.

In Sync, Assets and Audit, **Collections** is a section of its own
beside the libraries. Ticking **All collections** includes every group, so
unticking one group keeps the rest; **Specific collections** lists each
collection Overture manages.

## Sync

**Full** sync imports everything and hides titles removed from the server,
keeping their files. **Incremental** sync, on a schedule, picks up newly added
media and can fetch OvertureDB art and OvertureDB or ThemerrDB themes for it.
Run a full sync first.

In a full sync, **All collections** refreshes collection metadata and members;
a group runs its set and syncs its collections. Only Sync changes collections
on the servers: see [Saving and syncing](collections/index.md#saving-and-syncing).

With several servers, one that does not answer gets an **Error** line and
keeps its titles and collections as they were; the others sync as usual. A
collection missing from a server's list, as while the server starts, counts as
gone only once the server says it does not hold it.

## Assets

![The Assets form with two servers' libraries, the art types and the sources in order](../images/operations-assets-light.webp#gh-light-mode-only)
![The Assets form with two servers' libraries, the art types and the sources in order](../images/operations-assets-dark.webp#gh-dark-mode-only)

| Source             | Art | Themes | What it does                                                                   |
| ------------------ | --- | ------ | ------------------------------------------------------------------------------ |
| OvertureDB         | ✓   | ✓      | The community's choice, from the catalog.                                      |
| Local art matching | ✓   |        | Finds where the art on disk came from and saves that link.                     |
| Mediux             | ✓   |        | The art of the most downloaded Set. Listed last and not ticked until you do.   |
| ThemerrDB          |     | ✓      | The theme OvertureDB includes from ThemerrDB.                                  |
| YouTube search     |     | ✓      | Titles only. Takes the first of the top 10 results within the duration limits. |

Collection art comes from OvertureDB, Mediux, or local art matching against the
server's current image, and is uploaded to every server's copy.

Mediux is asked only about titles its own index says it has art for. Art
already chosen from Mediux is kept while Mediux still offers it, also when
another Set becomes more popular. Otherwise a season's poster comes from a Set
the show already uses, starting with the nearest season's, and from the most
downloaded Set only when none of those has one.

The log has a **Queued** line for each download, then **Downloaded** or
**Error** as it ends, naming the title or collection and the asset, such as
`Alien (poster)`. A title that leaves the library mid-run is **Skipped**.

### How Assets treats existing choices and files

Each source list holds **Current selection**: what a slot holds now. Sources
above it may replace that; sources below it only fill empty slots. First, the
default, keeps everything you have. For example, OvertureDB above it and
YouTube search below replaces your themes with curated ones and searches only
for missing ones.

| Slot holds                    | A source above Current selection finds | Nothing above it finds |
| ----------------------------- | -------------------------------------- | ---------------------- |
| A saved choice, in place      | Replaced                               | Kept                   |
| A saved choice, missing       | Replaced                               | Downloaded again       |
| A theme Overture did not save | Replaced                               | Kept                   |
| Art Overture did not save     | Every source is asked                  | Every source is asked  |
| Nothing                       | Every source is asked                  | Every source is asked  |

A saved choice counts as missing when its file is gone, another program such
as Radarr or Sonarr replaced it, or a server copy shows something else.

Art on disk that nothing selects:

- **Local art matching** saves the link it came from.
- **OvertureDB** adopts an identical image. Below Current selection it
  replaces a similar one only within the match threshold; above it, it
  replaces it outright.

A slot is complete only with a choice Overture can put back: a link, an
upload or art it generates. Art you put in a folder yourself, such as a
ThePosterDB poster, stays partial until you
[upload it](artwork.md#upload-an-image) on its art tab, by pasting or dropping
the image there.

Saved choices include the art URLs Sync copies from your server, so a run
downloads those when no local file exists. A source never replaces a choice
with the same art, and a download identical to your file leaves it untouched.

**Skip recently checked** skips searches within the chosen window. Restoring a
missing saved choice always runs.

When an image host rate-limits Overture, as ThePosterDB often does, requests to
that host pause for as long as it asks (at least a minute, doubling while it
continues) and are retried up to three times. Other hosts carry on.

## Renamer

Renamer lists asset files whose names differ from [those the servers read](../reference/media-servers.md#where-titles-art-and-themes-are-kept);
rename the ones you tick. A file whose slot is already taken, such as
`folder.jpg` beside `poster.jpg`, is a **conflict**: it cannot be renamed, but
**Delete** removes it, after asking. Delete removes only images and MP3s whose
name says they are a theme, never a file Overture reads, and servers reload the
affected titles. Neither replaces an existing file.

## Audit

Audit compares the files on disk, and optionally the art and themes
Overture holds for collections, with what each server shows and plays, one
result per server. Each result opens its title or collection. **Fix** the selected differences, and the audit checks that
they took effect. A collection outside its active dates that no server holds
is left out. If a server still shows other art, check its
[settings](../install/media-servers.mdx) and the competing file names in
the [media server comparison](../reference/media-servers.md#where-titles-art-and-themes-are-kept).

## Logs and results

![The log of a finished sync of two servers, with a filter per outcome](../images/operations-sync-light.webp#gh-light-mode-only)
![The log of a finished sync of two servers, with a filter per outcome](../images/operations-sync-dark.webp#gh-dark-mode-only)

A run's log has a filter per outcome, counting the targets each line names, and
one per server when several are involved, coloured by kind (Plex amber,
Jellyfin purple, Emby green). Sync logs each managed collection on each server:

| Outcome   | Means                                                                                      |
| --------- | ------------------------------------------------------------------------------------------ |
| Added     | Created, with how many titles it holds                                                     |
| Updated   | Titles added or removed, with how many of each                                             |
| Unchanged | Holds the same titles                                                                      |
| Removed   | Deleted, and why: a library left it, its set or season ended, or it fell below its minimum |
| Skipped   | Left alone, and why, such as out of season or below its minimum                            |
| Error     | What the server refused; the other collections still sync                                  |

## Schedules

Schedules use five-field cron in the server's time zone (`TZ`); the next run
shows in your browser's time. A schedule keeps its libraries, groups and
collections; a Sync schedule saved with every library also covers libraries
added later. [Notifications](notifications.md) can announce finished runs.

## Bulk edits

**Filters & operations** in the library sidebar acts on the filtered titles:
run Assets on them, change monitoring, or remove art or themes (see
[Remove artwork](artwork.md#remove-artwork)).
