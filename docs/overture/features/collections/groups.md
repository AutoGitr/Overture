---
sidebar_position: 4
title: Groups
description: Shared settings, defaults, separators and what happens when a group goes.
---

# Groups

Every managed collection belongs to a group, shared by movies and shows. A
group is made by naming it: in a collection's **Group**, in **Adopt** or
**Assign group**, or by creating a [set](sets.md). Schedules keep a renamed
group chosen.

## A group's page

Click a group in the sidebar to open its page (on a phone, tap its name at the
top of the list). Like a collection's page it has:

1. **Setup**: the name, which **Rename** changes; for a set, what it splits by,
   its title template and libraries.
2. **Content**: a set's values and conditions. **Stop the set** turns its
   collections into ordinary ones that stay in the group.
3. **Members**: the group's collections. Outside a set, **Add collections**
   moves any number of collections from other groups into this one at once,
   picked from a filterable list. A set's own collections are not offered.
4. **Settings** and **Active dates**: defaults its collections inherit.

**Save** stores the group; its collections get its settings with their next
sync. **Save and Sync** saves and opens Sync with only this group chosen.

## Defaults

A group's settings match the global ones under **Settings → Collections**.
**Default** inherits from the group, then the global default, and names the
value it inherits. A smart collection never takes a group's **Custom** order,
which Plex cannot apply to it; it takes the next order in line.

## Separators

**Separator**, on Plex only, heads a group with an empty collection titled
after it, with a generated poster, in each library the group uses. It needs
the group's sort titles to start with its name, so turning it on sets **Sort
title** to `{group} {title}` when needed. Choose per group:

- **Grouped**: **Sort title** `{group} {title}` and **Separator** on. The
  collections sit together under the separator.
- **By name**: no **Sort title**; each collection sorts by its own title, and
  there is no separator.

Sort titles drop a leading "The", "A" or "An", so _The Matrix_ in _The Sagas_
sorts as `Sagas Matrix`. The separator follows its group: renaming the group
renames it, and turning it off or deleting the group removes it. It is not
listed among the collections.

An empty collection under **Unmanaged** with the group's name becomes the
separator. Any other collection with that name in the group's Plex libraries
stops the separator: rename or delete it, or rename the group.

## Deleting a group

**Delete group** asks what happens to its collections: move them to another
group, orphan them (the server keeps them, listed under **Unmanaged**), or
delete them from Overture and the server.
