<!-- prettier-ignore -->
<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/AutoGitr/Overture/main/frontend/public/brand/overture-logo-stacked-dark.svg" />
  <img src="https://raw.githubusercontent.com/AutoGitr/Overture/main/frontend/public/brand/overture-logo-stacked-light.svg" alt="Overture" width="260" />
</picture>

_Artwork, collections & themes for Plex, Jellyfin and Emby_

[![Release](https://img.shields.io/github/v/release/AutoGitr/Overture?color=2ea44f&label=Release)](https://github.com/AutoGitr/Overture/releases)
[![CI](https://img.shields.io/github/actions/workflow/status/AutoGitr/Overture/ci.yml?label=CI)](https://github.com/AutoGitr/Overture/actions)
![Python](https://img.shields.io/badge/Python-3.15-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)
![Svelte](https://img.shields.io/badge/Svelte-5-FF3E00?logo=svelte&logoColor=white)
[![License](https://img.shields.io/badge/License-AGPL--3.0-337ab7)](https://github.com/AutoGitr/Overture/blob/main/LICENSE)

**[Read the documentation](https://autogitr.github.io/Overture/overture)** to install, set up and use Overture.

</div>

Overture gives you complete control of your media library's look and sound.
Choose posters, backgrounds, season posters and theme songs yourself, or let
scheduled runs handle it automatically with the community picks in
[OvertureDB](https://github.com/AutoGitr/OvertureDB).

Your choices are saved as ordinary files beside your media, named the way your
media server expects, so they are backed up with it and survive server
reinstalls or switches.

<p align="center">
  <img src="https://raw.githubusercontent.com/AutoGitr/Overture/main/docs/overture/images/movie-background-split.webp" alt="Backgrounds for The Cabinet of Dr. Caligari from Plex and Jellyfin, in light mode above a diagonal and dark mode below it" />
</p>

<table>
  <tr>
    <td width="50%" align="center">
      <b>Compare artwork</b><br />
      <i>Every server, TMDB and OvertureDB on one page</i><br /><br />
      <picture>
        <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/AutoGitr/Overture/main/docs/overture/images/movie-poster-dark.webp" />
        <img src="https://raw.githubusercontent.com/AutoGitr/Overture/main/docs/overture/images/movie-poster-light.webp" alt="Poster candidates for Metropolis from Plex and Jellyfin" />
      </picture>
    </td>
    <td width="50%" align="center">
      <b>Preview themes</b><br />
      <i>Play community picks and YouTube results</i><br /><br />
      <picture>
        <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/AutoGitr/Overture/main/docs/overture/images/movie-themes-dark.webp" />
        <img src="https://raw.githubusercontent.com/AutoGitr/Overture/main/docs/overture/images/movie-themes-light.webp" alt="Four theme songs for Sintel, ready to play and select" />
      </picture>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <b>Build collections from 50+ criteria</b><br />
      <i>Kept in sync on every media server</i><br /><br />
      <picture>
        <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/AutoGitr/Overture/main/docs/overture/images/collection-configure-dark.webp" />
        <img src="https://raw.githubusercontent.com/AutoGitr/Overture/main/docs/overture/images/collection-configure-light.webp" alt="Nested criteria for a collection, such as decade, duration, genre and director" />
      </picture>
    </td>
    <td width="50%" align="center">
      <b>Automate with your own source order</b><br />
      <i>Scheduled runs that keep your own choices</i><br /><br />
      <picture>
        <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/AutoGitr/Overture/main/docs/overture/images/operations-assets-dark.webp" />
        <img src="https://raw.githubusercontent.com/AutoGitr/Overture/main/docs/overture/images/operations-assets-light.webp" alt="A run over Plex and Jellyfin libraries, with its sources in order" />
      </picture>
    </td>
  </tr>
</table>

## Features

- **Artwork in one place.** Compare candidates from your media server, TMDB and
  OvertureDB, sorted by resolution and ranked by visual similarity to your
  existing selection, or paste a link or upload your own.
- **Themes with a preview.** Choose from OvertureDB, the community catalog that
  also includes [ThemerrDB](https://github.com/LizardByte/ThemerrDB)'s themes,
  search YouTube or paste a link, and save as MP3 with optional loudness
  normalization.
- **Collections that maintain themselves.** Build collections from criteria,
  TMDB franchises and lists, MDBList lists and people, or one per decade, genre
  or studio; Overture keeps them in sync and can request missing titles from
  Radarr or Sonarr.
- **Automation you control.** Schedule library syncs and artwork or theme runs,
  with your own sources and order; saved choices are kept by default.
- **Choose ahead of time.** Pick art and themes for titles you don't have yet;
  Overture downloads them when the media arrives.
- **Keep the library tidy.** Renamer standardizes asset filenames, and Audit
  checks that your server shows and plays the files on disk.
- **Installable app.** Install Overture from the browser on desktop or phone.

## Contributing

Share artwork and theme selections with OvertureDB from inside Overture, or
help improve Overture itself with the [contributor guide](https://autogitr.github.io/Overture/overture/developer/contributing).
Report security issues [privately](SECURITY.md).

## License

Overture is licensed under [AGPL-3.0](../LICENSE).
