/** A managed collection a run can choose by itself. */
export type ChoosableCollection = {
  id: number;
  title: string;
  /** The group it belongs to. */
  group: string;
};

export function toggleSelectedValue<T extends string | number>(
  values: readonly T[],
  value: T,
): T[] {
  return values.includes(value)
    ? values.filter((current) => current !== value)
    : [...values, value];
}

export function filterAvailableValues(
  selectedValues: readonly string[],
  availableValues: readonly string[],
): string[] {
  const available = new Set(availableValues);
  return selectedValues.filter((value) => available.has(value));
}

/**
 * The collections a run covers: every one, or the chosen groups and single
 * collections. Choosing a group or every collection takes in the collections
 * it covers, so `ids` names only what nothing else covers.
 */
export type CollectionChoice = {
  all: boolean;
  groups: string[];
  ids: number[];
};

/** Choose every collection, or none. */
export function chooseEveryCollection(checked: boolean): CollectionChoice {
  return { all: checked, groups: [], ids: [] };
}

/** Whether a run over *choice* covers any collection. */
export function choosesCollections(choice: CollectionChoice): boolean {
  return choice.all || choice.groups.length > 0 || choice.ids.length > 0;
}

/** Choose *groups* beside the single collections none of them covers. */
export function chooseCollectionGroups(
  choice: CollectionChoice,
  groups: string[],
  collections: readonly ChoosableCollection[],
): CollectionChoice {
  return { all: false, groups, ids: chosenApart(choice.ids, collections, groups) };
}

/** Toggle a collection that no chosen group covers. */
export function toggleCollection(choice: CollectionChoice, id: number): CollectionChoice {
  return { ...choice, ids: toggleSelectedValue(choice.ids, id) };
}

/** A saved choice, less groups and collections that no longer exist. */
export function availableChoice(
  choice: CollectionChoice,
  available: readonly string[],
  collections: readonly ChoosableCollection[],
): CollectionChoice {
  if (choice.all) return chooseEveryCollection(true);
  const groups = filterAvailableValues(choice.groups, available);
  return { all: false, groups, ids: chosenApart(choice.ids, collections, groups) };
}

/** The chosen collections that still exist and that no chosen group covers. */
function chosenApart(
  ids: readonly number[],
  collections: readonly ChoosableCollection[],
  groups: readonly string[],
): number[] {
  const chosen = new Set(ids);
  return collections
    .filter((row) => chosen.has(row.id) && !groups.includes(row.group))
    .map((row) => row.id);
}

/** The groups and collections *choice* names, as a request does: the server refuses an empty list. */
export function chosenCollections({ groups, ids }: CollectionChoice) {
  return {
    collection_groups: groups.length > 0 ? groups : null,
    collection_ids: ids.length > 0 ? ids : null,
  };
}

/** The titles of the chosen collections that still exist. */
export function chosenTitles(
  ids: readonly number[] | null | undefined,
  collections: readonly ChoosableCollection[],
): string[] {
  const chosen = new Set(ids);
  return collections.filter((row) => chosen.has(row.id)).map((row) => row.title);
}
