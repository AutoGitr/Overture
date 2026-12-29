import { createQuery } from "@tanstack/svelte-query";
import {
  listCollectionGroupsOptions,
  listCollectionsOptions,
} from "../../generated/rest/@tanstack/svelte-query.gen";
import type { ChoosableCollection } from "../utils/popupSelection";
import { toOptions, type SelectOption } from "../utils/selectOptions";

/** The groups a collection can join, by name, with the one it *held* among them. */
export function groupOptions(groups: readonly string[], held = ""): SelectOption[] {
  const names = [...groups, ...(held ? [held] : [])];
  return toOptions(
    names
      .filter((name, index) => names.indexOf(name) === index)
      .toSorted((a, b) => a.localeCompare(b)),
  );
}

/** Every collection group's name, as runs that choose groups list them. */
export function collectionGroupNames(enabled: () => boolean): () => string[] {
  const query = createQuery(() => ({ ...listCollectionGroupsOptions(), enabled: enabled() }));
  const names = $derived((query.data ?? []).map((group) => group.name));
  return () => names;
}

/** The collections a run can choose one by one: those Overture manages, by title. */
export function choosableCollections(enabled: () => boolean): () => ChoosableCollection[] {
  const query = createQuery(() => ({ ...listCollectionsOptions(), enabled: enabled() }));
  const rows = $derived(
    (query.data ?? [])
      .flatMap((row) =>
        // Only a collection Overture manages is in a group, and every one is.
        row.managed && row.kind !== "separator" && row.collection_group
          ? [{ id: row.id, title: row.title, group: row.collection_group }]
          : [],
      )
      .toSorted((a, b) => a.title.localeCompare(b.title)),
  );
  return () => rows;
}
