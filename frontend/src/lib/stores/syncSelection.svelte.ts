import { chooseEveryCollection, type CollectionChoice } from "../utils/popupSelection";
import { isNumber, isString } from "../utils/guards";
import { flag, listOf, readJson, renameInStoredList, writeJson } from "../utils/storage";

/** The groups and collections a shortcut opens the Sync tab with. */
export type SyncFocus = {
  groups?: string[];
  collectionIds?: number[];
};

/** What the Sync tab runs; a run or schedule saves it for the next visit. */
class SyncSelection {
  /** The chosen libraries; `null` until a choice is made means all of them. */
  libraries = $state<string[] | null>(null);
  collections = $state<CollectionChoice>(chooseEveryCollection(true));
  #focused = false;

  /** Start a visit from the saved choice, unless a shortcut just chose what to sync. */
  restore(): void {
    if (this.#focused) {
      this.#focused = false;
      return;
    }
    this.libraries = readJson("syncPopup_selectedLibraries", (stored) =>
      Array.isArray(stored) ? stored.filter(isString) : null,
    );
    this.collections = {
      all: readJson("syncPopup_includeCollections", flag(true)),
      groups: readJson("syncPopup_collectionGroups", listOf(isString, [])),
      ids: readJson("syncPopup_collectionIds", listOf(isNumber, [])),
    };
  }

  /** Remember the choice, with the libraries it resolved to. */
  save(libraries: string[]): void {
    writeJson("syncPopup_selectedLibraries", libraries);
    writeJson("syncPopup_includeCollections", this.collections.all);
    writeJson("syncPopup_collectionGroups", this.collections.groups);
    writeJson("syncPopup_collectionIds", this.collections.ids);
  }

  /** Keep a renamed group chosen, now and for the next visit. */
  renameGroup(name: string, replacement: string): void {
    this.collections.groups = this.collections.groups.map((group) =>
      group === name ? replacement : group,
    );
    renameInStoredList("syncPopup_collectionGroups", name, replacement);
  }

  /** Choose only these groups and collections, and no library, for the next visit. */
  focus({ groups = [], collectionIds = [] }: SyncFocus): void {
    this.libraries = [];
    this.collections = { all: false, groups, ids: collectionIds };
    this.#focused = true;
  }
}

export const syncSelection = new SyncSelection();
