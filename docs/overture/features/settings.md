---
sidebar_position: 10
title: Settings
description: Application, collection default and appearance settings in the web interface.
---

# Settings

Open **Settings** from the top-right menu and choose **Save** to apply.
**Reset to defaults** fills in the defaults; nothing is saved until you
confirm. **Appearance** is stored per browser, everything else in the
database. Connections, sign-in and workers are
[environment variables](../install/environment-variables.md).

## Workflow

| Setting                            | Default                  | Description                                                                  |
| ---------------------------------- | ------------------------ | ---------------------------------------------------------------------------- |
| **Workflow**                       | `Art & Themes`           | What review and auto-advance cover: `Art`, `Art & Themes` or `Themes`        |
| **Auto-match art on load**         | Off                      | Match art candidates when an item opens                                      |
| **Auto-search themes on load**     | On                       | Search YouTube when a title's **Themes** tab opens                           |
| **Auto-advance**                   | `Slots and items`        | After saving, go to the next incomplete slot (`Slots`) or also the next item |
| **Skip completed slots and items** | On                       | Skip complete ones when advancing                                            |
| **Auto-unmonitor**                 | `Art and theme complete` | Unmonitor an item once `Art`, `Theme`, either or both are complete, or `Off` |

## Artwork

| Setting                                    | Default                      | Description                                                      |
| ------------------------------------------ | ---------------------------- | ---------------------------------------------------------------- |
| **Aspect ratio control**                   | `Strict`                     | Flag art whose shape misses the slot: `Strict`, `Lenient`, `Off` |
| **Skip TMDB images from media server**     | Off                          | Hide TMDB-hosted candidates your server returns                  |
| **Disable fetching art from media server** | Off                          | Hide your server's art from the candidates until you load it     |
| **Show art from Mediux**                   | On                           | Offer Mediux's art and Sets; off, Mediux is never contacted      |
| **TMDB and Mediux image languages**        | `English and undefined only` | Or `All languages`                                               |

## Themes

| Setting                      | Default                           | Description                                            |
| ---------------------------- | --------------------------------- | ------------------------------------------------------ |
| **Theme search query**       | `{title} {year} main theme music` | YouTube query template; `{title}` and `{year}` fill in |
| **Shortest theme (seconds)** | `20`                              | `0`–`3600`                                             |
| **Longest theme (seconds)**  | `600`                             | `0`–`3600`                                             |
| **Normalize theme loudness** | On                                | Level downloaded themes with FFmpeg                    |

## Collections

Defaults every collection inherits unless its [group](collections/groups.md)
or [itself](collections/managing.md) sets its own:

- **Management:** **Import new server collections as unmanaged** (On).
- **Sources:** **TMDB region** (`US`), for charts, streaming availability and
  TMDB facts.
- **Membership:** **Sync mode** (`Sync` or `Append`), **Minimum members** (`2`,
  `1`–`100`) and **Below minimum** (`Remove from server` or `Keep on server`).
- **Automation:** **Automatic art** source order (`OvertureDB`, `TMDB`,
  `Mediux`, `Generate`; off by default), **Generated colours**, **Generated poster
  group**, **OvertureDB posters** style order, **Background** and **Theme**
  requirements, and **Automatic theme**.
- **Radarr / Sonarr:** **Request missing**, quality profile and **Search when
  added**. Requests go to the root folder holding their library's titles.
- **Display & titles:** **Sort**, Plex **Collection mode**, **Collection
  filtering**, visibility on **Library recommended**, **Home** and **Shared
  users' home**, **Sort title** and **Summary** templates, and **When
  inactive** for seasonal collections.

## OvertureDB

| Setting                              | Default | Description                                                                   |
| ------------------------------------ | ------- | ----------------------------------------------------------------------------- |
| **Enable OvertureDB**                | On      | Daily catalog downloads and its art, theme and **No theme** picks             |
| **Trust OvertureDB's No theme flag** | On      | A title the catalog marks as having no theme counts as complete; runs skip it |
| **Browse OvertureDB in the sidebar** | On      | Show the catalog beside your library; off hides the switch and catalog links  |

## Appearance

| Setting                   | Description                                    |
| ------------------------- | ---------------------------------------------- |
| **Theme**                 | `System`, `Light` or `Dark`                    |
| **Increase contrast**     | Stronger surfaces and borders                  |
| **Accent color**          | Buttons, focus rings and active tabs           |
| **Show background image** | Each title's backdrop behind the detail header |
