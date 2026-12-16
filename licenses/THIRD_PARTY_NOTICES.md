# Third-party notices

Overture is distributed under the AGPL-3.0-only license in `LICENSE`. It
incorporates the open-source components and identification marks below. The
release image keeps Python and frontend dependency license files under
`/usr/share/licenses/overture/dependencies`, and every release publishes an SPDX
SBOM for each image platform. The native archive keeps these notices and the
frontend licenses in `licenses/`; each Python package keeps its license in its
`dist-info` folder, and the bundled python-build-standalone runtime keeps
CPython's license.

## Runtime libraries

| Component | License |
| --- | --- |
| aiosqlite, Alembic, FastAPI, jsonschema, Pydantic, Pydantic Settings, SQLAlchemy, SQLModel | MIT |
| greenlet | MIT and Python Software Foundation License Version 2 |
| argon2-cffi, python-dotenv | MIT |
| argon2-cffi-bindings | MIT (bundled Argon2 reference implementation: Apache-2.0 or CC0-1.0) |
| tzdata | Apache-2.0 |
| CPython | Python Software Foundation License Version 2 |
| blake3 | Apache-2.0 or CC0-1.0 |
| Authlib, httpx2, joserfc | BSD-3-Clause |
| Pillow | MIT-CMU |
| fontTools | MIT |
| Starlette, Uvicorn | BSD-3-Clause |
| yt-dlp | Unlicense |
| yt-dlp-ejs | Unlicense, MIT, and ISC components |
| Svelte, Vite, TanStack Query, sv-router, clsx, Workbox | MIT |
| Lucide | ISC |
| Deno | MIT; official binary imported from `denoland/deno:bin`; license is in `licenses/Deno-LICENSE.txt` |
| FFmpeg and FFprobe | GPL-3.0-or-later build (`--enable-gpl --enable-version3`); static multi-arch binaries imported from `mwader/static-ffmpeg`; see the [upstream build configuration](https://github.com/wader/static-ffmpeg) and [FFmpeg legal page](https://ffmpeg.org/legal.html). |

Copyright notices and complete license texts supplied by these distributions
control if this summary differs from their metadata.

## Fonts

The web interface serves Inter v20 (Latin and Latin Extended, weights 400-700)
from the [Fontsource](https://fontsource.org/fonts/inter) v5.3.2 distribution of
[Inter](https://github.com/rsms/inter), and JetBrains Mono (Latin and Latin
Extended, weights 100-800) from the
[Fontsource](https://fontsource.org/fonts/jetbrains-mono) v5.3.1 distribution of
[JetBrains Mono](https://github.com/JetBrains/JetBrainsMono), both under
the SIL Open Font License 1.1 in `frontend/public/fonts/OFL.txt`.

Art Overture generates from collection titles uses the
[Noto](https://notofonts.github.io/) fonts Noto Sans, Noto Sans Arabic, Hebrew,
Devanagari, Thai, Symbols and Symbols 2, Noto Sans CJK JP and Noto Emoji, under
the SIL Open Font License 1.1 in `src/overture/utils/fonts/OFL.txt`.

## Service marks and logos

The TMDB, TVDB, IMDb, Letterboxd, The Poster Database, Fanart.tv, YouTube,
GitHub, Plex, Jellyfin, and Emby marks are used only to identify links to those
services. They remain the property of their respective owners. Source and
brand-guideline links are recorded below. Overture is not endorsed by or
affiliated with those services.

| Owner | Brand guidelines | Source |
| :--- | :--- | :--- |
| TMDB | https://www.themoviedb.org/about/logos-attribution | https://www.themoviedb.org/assets/2/v4/logos/v2/blue_square_2-d537fb228cf3ded904ef09b136fe3fec72548ebc1fea3fbbd1ad9e36364db38b.svg |
| TVDB | None found | https://thetvdb.com/apple-touch-icon-180x180.png |
| IMDb | https://brand.imdb.com/ | No SVG url found, `IMDb_Square_GoldBKG.svg` from brand page download used. |
| Letterboxd | https://letterboxd.com/about/brand/ | https://a.ltrbxd.com/logos/letterboxd-decal-dots-pos-rgb.svg |
| TPDb | https://theposterdb.com/branding | https://theposterdb.com/assets/logos/icon/color.svg |
| Fanart | None found | https://fanart.tv/icon.svg |
| YouTube | https://brand.youtube/ | No SVG url or icon download found, `yt_icon_red_digital.png` from brand page download used. |
| GitHub | https://brand.github.com/foundations/logo | No SVG url found, `GitHub_Invertocat_White.svg` from brand page download used. |
| Plex | https://www.plex.tv/press/brand/ | https://cdn.jsdelivr.net/gh/homarr-labs/dashboard-icons/svg/plex.svg |
| Jellyfin | https://jellyfin.org/docs/general/contributing/branding/ (CC BY-SA 4.0, © Jellyfin contributors) | https://raw.githubusercontent.com/jellyfin/jellyfin-ux/master/branding/SVG/icon-transparent.svg |
| Emby | None found | https://github.com/MediaBrowser/Emby.Resources/blob/master/images/svg_logos/out/EmbyLogo_Outset_15.svg |

## Downloaded catalog data

OvertureDB is not embedded in the application image. When a user opts in, its
catalog and applicable notices are downloaded from the separately maintained
OvertureDB publication. Those notices govern the catalog data. Its ThemerrDB
themes come from [LizardByte/ThemerrDB](https://github.com/LizardByte/ThemerrDB),
a separate project that Overture is not endorsed by or affiliated with.
