<!-- prettier-ignore -->
<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/AutoGitr/Overture/main/.github/brand/overture-logo-stacked-dark.svg" />
  <img src="https://raw.githubusercontent.com/AutoGitr/Overture/main/.github/brand/overture-logo-stacked-light.svg" alt="Overture" width="260" />
</picture>

_Artwork, collections & themes for Plex, Jellyfin and Emby_

[![Release](https://img.shields.io/github/v/release/AutoGitr/Overture?color=2ea44f&label=Release)](https://github.com/AutoGitr/Overture/releases)
[![CI](https://img.shields.io/github/actions/workflow/status/AutoGitr/Overture/ci.yml?label=CI)](https://github.com/AutoGitr/Overture/actions)
[![Coverage](https://img.shields.io/badge/Coverage-100%25-2ea44f)](https://github.com/AutoGitr/Overture/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/Python-3.15-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)
![Svelte](https://img.shields.io/badge/Svelte-5-FF3E00?logo=svelte&logoColor=white)
[![License](https://img.shields.io/badge/License-AGPL--3.0-337ab7)](https://github.com/AutoGitr/Overture/blob/main/LICENSE)

**[Read the documentation](https://autogitr.github.io/Overture/overture)** to install, set up and use Overture.

</div>

Overture gives you complete control of the artwork, theme music and collections
of your Plex, Jellyfin and Emby libraries. Choose everything yourself, or
automate it with [OvertureDB](https://github.com/AutoGitr/OvertureDB), the
community catalog of art and themes.

## Features

- **Artwork:** Choose posters, backgrounds and season posters from your media
  servers, TMDB, Mediux and OvertureDB, or upload your own.
- **Theme music:** Preview and save themes from OvertureDB, LizardByte's
  [ThemerrDB](https://github.com/LizardByte/ThemerrDB) and YouTube.
- **Collections:** Build them from 50+ criteria, lists, franchises and people, or
  create one per decade, genre or studio. Overture keeps them in sync and can
  request missing titles from Radarr and Sonarr.
- **Automation:** Schedule library syncs and artwork and theme downloads, with
  the sources and order you choose.
- **Local files:** Art and themes are saved beside your media, so all your
  servers can use them and they survive reinstalls.
- **Future titles:** Choose art and themes before you have the media. Overture
  downloads them when it arrives.
- **Maintenance:** Rename artwork and theme files with nonstandard names, and
  find and fix the ones your servers don't show or play.
- **Web app:** Install Overture from your browser on desktop or phone.

## Screenshots

### Light and dark mode

Overture follows your system's mode, or you can set light or dark yourself. You
can also choose an accent color and increase the contrast.

<img src="https://raw.githubusercontent.com/AutoGitr/Overture/main/docs/overture/images/movie-background-split.webp" alt="Backgrounds for The Cabinet of Dr. Caligari from Plex and Jellyfin, in light mode above a diagonal and dark mode below it" />

### Compare artwork

See posters, backgrounds and season posters from your media servers, TMDB,
Mediux and OvertureDB on one page, highest resolution first. Click one to save
it, find the closest matches to your current art, or paste, drop or upload your
own.

<a href="https://raw.githubusercontent.com/AutoGitr/Overture/main/docs/overture/images/movie-poster-dark.webp">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/AutoGitr/Overture/main/docs/overture/images/movie-poster-dark.webp" />
    <img src="https://raw.githubusercontent.com/AutoGitr/Overture/main/docs/overture/images/movie-poster-light.webp" alt="Poster candidates for Metropolis from Plex and Jellyfin" />
  </picture>
</a>

### Preview themes

Play themes from OvertureDB and YouTube before you choose. Overture searches
YouTube when you open a title and saves your choice as an MP3, with optional
loudness normalization.

<a href="https://raw.githubusercontent.com/AutoGitr/Overture/main/docs/overture/images/movie-themes-dark.webp">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/AutoGitr/Overture/main/docs/overture/images/movie-themes-dark.webp" />
    <img src="https://raw.githubusercontent.com/AutoGitr/Overture/main/docs/overture/images/movie-themes-light.webp" alt="Four themes for Sintel, ready to play and select" />
  </picture>
</a>

### Build collections from 50+ criteria

Combine genres, ratings, people, video and audio formats, streaming services and
TMDB or MDBList lists in nested groups. Overture suggests values from your
library as you type and shows how many titles have each. Search TMDB for people
and franchises by name, and preview the members before you save.

<a href="https://raw.githubusercontent.com/AutoGitr/Overture/main/docs/overture/images/collection-configure-dark.webp">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/AutoGitr/Overture/main/docs/overture/images/collection-configure-dark.webp" />
    <img src="https://raw.githubusercontent.com/AutoGitr/Overture/main/docs/overture/images/collection-configure-light.webp" alt="Nested criteria for a collection, such as decade, duration, genre and director" />
  </picture>
</a>

### Automate with your own source order

Fill your whole library with art and themes in one run, now or on a schedule.
Set the order of the sources, and which may replace what you have or only fill
gaps. Overture downloads missing files again.

<a href="https://raw.githubusercontent.com/AutoGitr/Overture/main/docs/overture/images/operations-assets-dark.webp">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/AutoGitr/Overture/main/docs/overture/images/operations-assets-dark.webp" />
    <img src="https://raw.githubusercontent.com/AutoGitr/Overture/main/docs/overture/images/operations-assets-light.webp" alt="A run over Plex and Jellyfin libraries, with its sources in order" />
  </picture>
</a>

## Contributing

Share your artwork and theme choices with OvertureDB from inside Overture. To
work on Overture itself, read the [contributor guide](https://autogitr.github.io/Overture/overture/developer/contributing).
Report security issues [privately](SECURITY.md).

## License

Overture is licensed under [AGPL-3.0](../LICENSE).

Overture and OvertureDB are independent projects, not affiliated with or
endorsed by Plex, Jellyfin, Emby, TMDB, Mediux, LizardByte (ThemerrDB) or any other
service they use.
