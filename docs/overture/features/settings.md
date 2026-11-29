---
sidebar_position: 10
title: Settings
description: Application, collection default and appearance settings in the web interface.
---

# Settings

Open **Settings** from the top-right menu. Changes apply once you choose
**Save**; **Reset to defaults** fills the form with Overture's defaults without
saving until you confirm.

**Appearance** preferences are stored per browser. All other settings are saved
in Overture's database. Connection, sign-in and worker settings live in
[Environment variables](../install/environment-variables.md).

## Workflow

| Setting                            | Default                  | Description                                                                                        |
| ---------------------------------- | ------------------------ | -------------------------------------------------------------------------------------------------- |
| **Workflow**                       | `Art & Themes`           | Focus on `Art`, `Art & Themes`, or `Themes` during review and auto-advance                         |
| **Auto-match art on load**         | Off                      | Look up art candidates automatically when opening an item                                          |
| **Auto-search themes on load**     | On                       | Search YouTube for themes when opening a title's **Themes** tab                                    |
| **Auto-advance**                   | `Slots and items`        | After saving, jump to the next incomplete slot (`Slots`), or to the next item (`Slots and items`)  |
| **Skip completed slots and items** | On                       | Skip completed slots and completed items when advancing                                            |
| **Auto-unmonitor**                 | `Art and theme complete` | Unmonitor an item automatically once `Art`, `Theme`, either, or both are complete (`Off` disables) |

## Artwork

| Setting                                    | Default                      | Description                                                                                          |
| ------------------------------------------ | ---------------------------- | ---------------------------------------------------------------------------------------------------- |
| **Aspect ratio control**                   | `Strict`                     | Flag posters or backgrounds whose shape differs from the slot target (`Strict`, `Lenient`, or `Off`) |
| **Skip TMDB images from media server**     | Off                          | Leave out TMDB-hosted candidates returned by your media server                                       |
| **Disable fetching art from media server** | Off                          | Omit your media server's current art from the candidate grid                                         |
| **TMDB image languages**                   | `English and undefined only` | Keep English and untagged TMDB artwork, or show `All languages` (when TMDB is configured)            |

## Themes

| Setting                      | Default                           | Description                                                               |
| ---------------------------- | --------------------------------- | ------------------------------------------------------------------------- |
| **Theme search query**       | `{title} {year} main theme music` | Query template used for YouTube searches; supports `{title}` and `{year}` |
| **Shortest theme (seconds)** | `20`                              | Minimum theme duration in seconds (`0`–`3600`)                            |
| **Longest theme (seconds)**  | `600`                             | Maximum theme duration in seconds (`0`–`3600`)                            |
| **Normalize theme loudness** | On                                | Normalize downloaded MP3 theme audio loudness with FFmpeg                 |

## Collections

Global collection defaults live here and can be overridden per group or per
collection (see [Managing collections](collections/managing.md) and
[Collection groups](collections/groups.md)):

- **Management:** **Import new server collections as unmanaged** (default On)
  controls whether newly discovered Plex, Jellyfin and Emby collections are
  imported as unmanaged.
- **Sources:** **TMDB region** (default `US`) sets the two-letter ISO 3166-1
  country code for TMDB charts, streaming availability and weekly TMDB fact
  lookups.
- **Membership:** **Sync mode** (`Sync` or `Append`, default `Sync`), **Minimum
  members** (default `2`, range `1`–`100`), and **Below minimum** (`Remove from
server` or `Keep on server`).
- **Automation:** **Automatic art** source order (`OvertureDB`, `TMDB`,
  `Generate`, default off), **Generated colours** (`Dark`, `Light`, `Accent`),
  **Generated poster group** (`Show` or `Hide`), **OvertureDB posters** style
  priority (default `Individual`), **Background** and **Theme** requirements,
  and **Automatic theme**.
- **Radarr / Sonarr:** **Request missing** plus default root folder, quality
  profile and **Search when added** when Radarr or Sonarr is configured.
- **Display & titles:** Default **Sort**, Plex **Collection mode** (`Library
default`, `Hide items`, `Show collection and items`, `Hide collection`),
  **Collection filtering** (`Admin's library` or `User's library`), **Library
  recommended**, **Home**, and **Shared users' home** visibility, default
  **Sort title** and **Summary** templates, and **When inactive** behaviour for
  seasonal collections.

## OvertureDB

- **Enable OvertureDB:** Enables daily catalog downloads and community artwork,
  theme and **No theme** suggestions. Cannot change while a catalog sync is
  running.
- **Trust OvertureDB's No theme flag:** Counts titles flagged with `no_theme` in
  OvertureDB as theme-complete so bulk theme runs skip them (default On).
- **Browse OvertureDB in the sidebar:** Lists the full catalog beside your
  library for browsing coverage and preparing contributions (default On).

## Appearance

Stored in the current browser only:

- **Theme:** `System`, `Light`, or `Dark`.
- **Increase contrast:** Higher-contrast UI surfaces and borders.
- **Accent color:** Custom accent colour across buttons, focus rings and active
  tabs.
- **Show background image:** Displays each title's backdrop behind the detail
  header.
