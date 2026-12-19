---
sidebar_position: 2
title: Artwork
description: Choosing, uploading and removing posters, backgrounds and season posters.
---

# Artwork

An item's art tab lists poster, background and season poster candidates from
your media server, TMDB, [Mediux](https://mediux.io) and OvertureDB, sorted by
resolution and ranked by similarity to your current art. Filter by aspect ratio and language. Saving a
choice downloads it beside the media under the name your server reads (see
[Files](files.md)).

![The poster candidates of Metropolis, from Plex and Jellyfin](../images/movie-poster-light.webp#gh-light-mode-only)
![The poster candidates of Metropolis, from Plex and Jellyfin](../images/movie-poster-dark.webp#gh-dark-mode-only)

![The background candidates of a movie, from Plex and Jellyfin](../images/movie-background-light.webp#gh-light-mode-only)
![The background candidates of a movie, from Plex and Jellyfin](../images/movie-background-dark.webp#gh-dark-mode-only)

![The season posters of a show](../images/show-seasons-light.webp#gh-light-mode-only)
![The season posters of a show](../images/show-seasons-dark.webp#gh-dark-mode-only)

Set `TMDB_READ_ACCESS_TOKEN` for TMDB candidates and TMDB search. Mediux needs
no key; each of its images names the creator who made it. Turn **Show art from
Mediux** off in [Settings](settings.md#artwork) to never contact it.

With **Disable fetching art from media server** on, a title's art tab offers
**Load from media servers**, which adds your servers' art to that tab once,
for a title TMDB has too little for, without changing the setting.

## Apply a whole Mediux Set

A Set is one creator's matching art. **Mediux Sets**, after TMDB's and your
media servers' images on a title's or collection's art tab, shows every Set that covers it in full. The most
downloaded come first, except that a small Set moves up to fill a row with room:

- A show's Set fills its poster, its background and the posters of the seasons
  you have.
- A movie's Set fills its poster and background.
- A franchise's Set fills the art of every movie of it in your library, and of
  its collections that Overture manages. It is listed on each of those movies
  as well as on the collection, the one you opened first. A collection needs a
  TMDB collection ID.

**Apply** uses every image of the Set, replacing what their slots hold. Click an
image to leave it out, or clear **Deselect all** and click those you want. Where
a Set has one image to apply, click it or **Apply**. Tick **Posters**, **Season
posters** and **Backgrounds** for the art you want: only those are shown and
applied, and your browser remembers the choice.

With `TMDB_READ_ACCESS_TOKEN` set, **Movies not in your library** shows a
franchise's other movies too. Using their art adds them to Overture, like a
choice made in [TMDB search](getting-started.md#tmdb-search): it downloads when a
sync finds their folders.

Images your aspect ratio setting refuses are not shown, nor is a Set left with
nothing to show. An image that cannot be saved is named, and the rest are
applied. The few images in no Set are listed after them. A Set's title opens its
page on Mediux.

Below the Sets come OvertureDB's art and, for a collection, art generated from
its title.

## Upload an image

Add art of your own to any slot, of a title, season or collection:

- **Upload image**, or paste or drop a JPEG or PNG file on the art tab.
- **Paste URL**, or paste or drop a link or an image dragged from another
  page, such as ThePosterDB.

An upload is kept for good in `uploads/` in the config directory and written
beside the media like any other art; a collection's goes to the servers.
Uploads show as the **Upload** source in filters and cannot be contributed to
OvertureDB, which takes public links only.

## Remove artwork

An art tab's status icon, which turns into a cross when you point at it (on a
phone, tap the open tab's icon), and **Remove art** in **Filters &
operations** ask what to remove, in any combination:

- **Forget the selection**
- **Delete the local file**
- **Delete from the media server**

Each option says how many it applies to, or why it cannot. Deleting from Plex
needs Plex Media Server 1.43.0 or later; the
[media server comparison](../reference/media-servers.md#where-titles-art-and-themes-are-kept)
says what each server shows afterwards. Overture only deletes JPEG, PNG and MP3 files, checked
by name and contents, inside the title's folder.

## Local art matching

Art already on disk is matched against the candidates Overture knows, so your
files get a source and a saved choice. Assets uses the same matching; see
[How Assets treats existing choices and files](operations.md#how-assets-treats-existing-choices-and-files).

## Review quickly

- Filter by missing art.
- Turn on **auto-advance** in [Settings](settings.md) to move from poster to
  background to theme to the next item as you save.
- `ArrowLeft`, `ArrowRight`, `Home` and `End` move between the focused art tabs;
  `/`, `Ctrl+K` or `Cmd+K` jumps to the sidebar search.
- Completed items can stop being monitored, so Assets runs leave them alone.
