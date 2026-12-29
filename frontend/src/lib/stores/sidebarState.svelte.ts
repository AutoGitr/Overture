import type { Slot } from "../utils/artTypes";
import type { SidebarTab } from "../utils/sidebar/sidebarShared";

/** A title, collection or catalog entry as auto-advance moves through them. */
export type AdvanceRecord = {
  /** The same for its sidebar row and its page. */
  key: string;
  /** Its slots in the order they are visited, and which are complete. */
  readonly slots: readonly { slot: Slot; complete: boolean }[];
  open: (slot: Slot) => void;
  /** Fetch what its page shows first when it opens on *slot*. */
  preload?: (slot: Slot) => void;
};

/** The sidebar's rows as auto-advance walks them from the row at *key*. */
export type AdvanceWalk = {
  key: string | null;
  view: string | null;
  records: readonly AdvanceRecord[];
};

/** What the mounted sidebar lists, as it lists it. */
export type SidebarListed = {
  /**
   * What the list shows and in which order: its scope, sort, filters and
   * search. Auto-advance starts its walk again when it changes.
   */
  readonly view: string;
  /** The library titles listed, including rows outside the virtual viewport. */
  readonly current: { type: SidebarTab; itemIds: number[] } | null;
  readonly listedCollections: { type: SidebarTab; collectionIds: number[] } | null;
  /** Its rows, including those outside the virtual viewport, in order. */
  readonly records: readonly AdvanceRecord[];
};

/**
 * The sidebar's lists as other views read them. The sidebar and its TMDB
 * search show theirs here while mounted; every value is read from them live.
 */
class SidebarState {
  listed = $state.raw<SidebarListed | null>(null);
  /** The rows of the TMDB search, while it is shown. */
  searched = $state.raw<{ readonly records: readonly AdvanceRecord[] } | null>(null);
  /** The order auto-advance goes through, kept from when it reached the open row. */
  walk = $state.raw<AdvanceWalk | null>(null);

  get view() {
    return this.listed?.view ?? null;
  }
  /** "Current sidebar items" operations act on these titles. */
  get current() {
    return this.listed?.current ?? null;
  }
  get collections() {
    return this.listed?.listedCollections ?? null;
  }
  /** The rows auto-advance moves through: the TMDB results, else the list's. */
  get records() {
    return (this.searched ?? this.listed)?.records ?? [];
  }

  /** Show *listed* until the returned cleanup, as an effect returns it, runs. */
  show(listed: SidebarListed) {
    this.listed = listed;
    return () => {
      if (this.listed === listed) this.listed = null;
    };
  }

  /** Show *searched* until the returned cleanup runs. */
  search(searched: { readonly records: readonly AdvanceRecord[] }) {
    this.searched = searched;
    return () => {
      if (this.searched === searched) this.searched = null;
    };
  }
}

export const sidebarState = new SidebarState();
