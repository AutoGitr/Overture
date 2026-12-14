---
sidebar_position: 6
title: Documentation
description: How this site is built from both repositories and previewed.
---

# Documentation

This site is built with [Docusaurus](https://docusaurus.io/) from `docs/` in
the Overture repository and deployed to GitHub Pages at
`autogitr.github.io/Overture`. It documents both products, and each
repository owns its own pages:

| Pages      | Source                                                         | Site path             |
| ---------- | -------------------------------------------------------------- | --------------------- |
| Overture   | `Overture/docs/overture/`                                      | `/overture/`          |
| OvertureDB | `OvertureDB/docs/`                                             | `/overturedb/`        |
| Changelog  | `Overture/.github/CHANGELOG.md`, copied by `bun run changelog` | `/overture/changelog` |

OvertureDB's pages are read from the sibling checkout, `../OvertureDB`, the
same layout the contract scripts use. There is no copy and no submodule: the
deploy workflow checks both repositories out and builds once. Set
`OVERTUREDB_DOCS` to another path, relative to `docs/`, when the checkout
lives elsewhere.

## Writing

Pages are Markdown with front matter. A `.md` file is CommonMark, as GitHub
renders it; a `.mdx` file may use components such as tabs. Admonitions
(`:::note`, `:::warning`) and Mermaid diagrams work in both. Order pages with
`sidebar_position` and folders with `_category_.json`; a folder's `index.md`
is its landing page.

Write for the person running Overture or contributing to OvertureDB: what it
does and how to use it, in the present tense, never how it was built or what
it used to do. Link between the two sets with site paths
(`/overturedb/contributing`), and within a set with relative file paths, so
links are checked.

## Screenshots

Screenshots are in `docs/overture/images/`. The README and the
[Unraid template](https://github.com/AutoGitr/unraid-templates) link to the
same files on `main`, so update both when you rename one. Take them from an
instance with Plex and Jellyfin and a demo library of openly licensed films,
never a private library or studio artwork, and credit any work whose license
asks for it here.

- Name them `<area>-<view>-<light|dark>.webp`, such as `movie-poster-dark.webp`,
  and take each in both color modes. Show both one after the other, ending the
  paths in `#gh-light-mode-only` and `#gh-dark-mode-only`, so the site shows the
  one that fits and enlarges it on click.
- The README's screenshots start with one view split along the diagonal, light
  above and dark below, named `<area>-<view>-split.webp`. Everywhere else,
  show a whole image in the reader's own mode.
- Show the whole app in a window of 1440×900 at twice the pixel density. Crop
  only collection criteria, wide enough to show the rest of the criteria.
- Show what the area is about: candidates and themes for movies and shows,
  criteria for collections.

The film art shown is in the public domain, from
[Wikimedia Commons](https://commons.wikimedia.org/), except the
[Elephants Dream poster](https://commons.wikimedia.org/wiki/File:ElephantsDreamPoster.jpg)
by Bassam Kurdali, Andy Goralczyk and the Blender Foundation, licensed under
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/), and the stills from
[Sintel](https://durian.blender.org/), © Blender Foundation, licensed under
[CC BY 3.0](https://creativecommons.org/licenses/by/3.0/), both shown scaled
down.

## Preview

```sh
cd docs
bun install --frozen-lockfile
bun run start        # http://localhost:3000/Overture/
```

`bun run ci` in `docs/` type-checks, checks formatting and builds the site;
`scripts/pre-commit-check.sh` runs it when the docs change. The build fails on a broken link or anchor in
either set of pages.
