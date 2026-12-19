---
sidebar_position: 6
title: Art and themes
description: Automatic and generated collection art, OvertureDB posters and collection themes.
---

# Art and themes

Collection posters and backgrounds come from OvertureDB, TMDB, Mediux, local art
matching against the server's image, your uploads, or art Overture generates;
they are uploaded to every server copy. Themes come from YouTube on the
**Themes** tab, or from OvertureDB and ThemerrDB in automatic and Assets runs.

A collection's art or theme is complete once every server copy shows what
Overture sent; otherwise it is partial, and hovering its status names the
copies missing it.

## Art generated from the title

Every collection's candidates end with a **Generated** row: one image per
style (dark, light, accent), drawn at 2000×3000 for posters and 3840×2160 for
backgrounds. A poster shows the title, with or without its group's name above
it; a background has no text, since the server draws the title over it.
Generated art is redrawn when the title or group changes.

## Automatic art

**Automatic art** (in Settings, per group or per collection) fills slots no
one chose when a collection syncs. Tick sources and drag them into order; the
first with any art wins:

- **OvertureDB**: catalog art, in the styles **OvertureDB posters** allows.
- **TMDB**: the franchise's art, or a listed person's photo.
- **Mediux**: the franchise's art from the most downloaded Set.
- **Generate**: art drawn from the title, in **Generated colours**, with or
  without the group (**Generated poster group**). Sources below it are never
  reached.

With nothing ticked it is off. The server's own art is never taken. A
collection whose **Background** is **Not needed** is complete with a poster
alone.

The **Background** tab also offers members' TMDB backgrounds, under
**Members**, fetched only when you open it.

## OvertureDB posters

**OvertureDB posters** (in Settings, per group or per collection) picks which
catalog poster a collection takes. Tick styles and drag them into order; the
first the catalog holds wins:

- **Individual**: the collection's own poster.
- **Matte**: the [DarkMatte layout](https://theposterdb.com/poster/668235),
  made with the `"Dark Matte"` overlay at
  [Poster Lab](https://postertools.org/poster-lab/).
- **Overlay**: the [Silva layout](https://theposterdb.com/poster/2503), made
  with the [Coverlabs Silva designer](https://www.coverlabs.studio/designer/silva).

With no ticked style available, the collection gets no OvertureDB poster but
still takes its OvertureDB background.

### Which style a chosen poster is

Every chosen poster remembers its style, which exports and **Contribute
issue** use:

- **Contribute to OvertureDB as**, on the **Poster** tab, sets the style of the
  poster you choose next.
- A poster from OvertureDB keeps its catalog style, shown on its card.
- A poster picked from Mediux is **Individual**, as creators there design each
  one for its collection. Paste its link instead to give it the style set above.
- Any other poster is **Individual**.

Matte and Overlay posters must be hosted on TMDB, ThePosterDB or Mediux to be
contributed. See the
[consistent collection posters](/overturedb/contributing/selection-guidelines#consistent-collection-posters)
guideline.

## Themes

**Theme** (in Settings, per group or per collection) says whether collections
need one; **Not needed** counts it complete and keeps Assets away. **Automatic
theme** takes OvertureDB and ThemerrDB picks in your Assets order. Jellyfin
needs `COLLECTIONS_PATH` for them, and Emby keeps none.

## What happens when

| When                                  | Art and themes                                                                                                                                         |
| ------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------ |
| You choose one                        | Downloaded once and sent to every copy. An inactive collection only records it.                                                                        |
| The collection syncs                  | Empty slots get **Automatic art** and **Automatic theme**; new or recreated copies get the chosen art and theme.                                       |
| A server syncs                        | Each copy's art and theme are compared with what Overture sent. A copy showing something else keeps the choice; the next sync or **Audit** resends it. |
| You remove one                        | **Forget** clears the choice; **Delete from the server** removes it from every copy.                                                                   |
| It goes inactive or below its minimum | The server copies go; the choices stay, and return with the copies.                                                                                    |
| You delete the collection             | Its copies, choices and queued downloads go.                                                                                                           |

A failed step, such as Automatic art, is reported after the members sync; the
other steps still run.
