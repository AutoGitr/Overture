---
sidebar_position: 3
title: Themes
description: Theme music from OvertureDB, ThemerrDB and YouTube, saved as MP3.
---

# Themes

Choose a pick from [OvertureDB](overturedb.md), the community catalog, search
YouTube, or paste a YouTube link; every candidate has a preview. OvertureDB
also includes the themes of [ThemerrDB](https://github.com/LizardByte/ThemerrDB),
a separate project by LizardByte, marked **ThemerrDB** and a source of their own
in runs.
Saving downloads it as `theme.mp3` beside the media, optionally
loudness-normalized. Servers play it once theme music is on; see
[Media server settings](../install/server-settings.mdx).

![Themes found for a movie, each with its preview](../images/movie-themes-light.webp#gh-light-mode-only)
![Themes found for a movie, each with its preview](../images/movie-themes-dark.webp#gh-dark-mode-only)

## YouTube search

A search shows up to 20 results within the duration limits, from the first 50
videos YouTube finds. **Auto-search themes on load** (Settings, on by default)
searches as you open a title. `THEME_DOWNLOAD_WORKERS` keeps parallel
downloads low, since YouTube blocks addresses that download too fast.

A failed download is logged with its cause and leaves the theme as it was; the
next run, or **Download** on the theme tab, tries again.

## Sign in to YouTube

When YouTube answers with **Sign in to confirm you're not a bot**:

1. In a private browser window, sign in to YouTube and export the cookies in
   Netscape `cookies.txt` format, for example with a local cookie-export
   extension. Close the window without signing out.
2. Save the file where Overture can read it, such as `/config/cookies.txt`.
3. Set `YOUTUBE_COOKIES_FILE` to its path and restart Overture.

Overture reads a copy at each download and never changes the file, so an
export saved over it is used without a restart. Export it again when YouTube
asks once more; while the file is missing or unreadable, theme downloads and
YouTube searches fail with an error naming it. A busy account can be limited, so use one for nothing else.
See yt-dlp's
[notes on YouTube cookies](https://github.com/yt-dlp/yt-dlp/wiki/Extractors#exporting-youtube-cookies).

## No theme

Some titles have no theme music. **No theme** in the OvertureDB view drafts
that flag; once the catalog has it, the title's theme counts as complete and
theme runs skip it. **Settings → OvertureDB → Trust OvertureDB's No theme
flag** controls this.

## Remove themes

The theme tab's status icon, and **Remove themes** in **Filters &
operations**, work like [removing artwork](artwork.md#remove-artwork).

## Collection themes

Search YouTube or paste a link on a collection's **Themes** tab, or let
**Automatic theme** and Assets runs take OvertureDB and ThemerrDB picks in your
order. Jellyfin needs [`COLLECTIONS_PATH`](../install/media-servers.mdx) for
them, and Emby keeps none.

## Contributing themes

OvertureDB takes themes from 20 seconds to 10 minutes long; see the
[theme requirements](/overturedb/contributing/selection-guidelines#theme-requirements).
