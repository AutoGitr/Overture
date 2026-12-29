import { createQuery } from "@tanstack/svelte-query";
import type { MediaItemSummary } from "../../../generated/rest/types.gen";
import {
  listCatalogEntriesOptions,
  listCollectionGroupsOptions,
  listCollectionsOptions,
} from "../../../generated/rest/@tanstack/svelte-query.gen";
import { sidebarGroup } from "../../router/routes";
import { settingsState } from "../../stores/settingsState.svelte";
import { uiState } from "../../stores/uiState.svelte";
import { ListFilter } from "./listFilter.svelte";
import { catalogRowRecord, collectionRecord, itemRecord } from "../advanceRecords";
import type { AdvanceRecord } from "../../stores/sidebarState.svelte";
import {
  sidebarGroupNames,
  inCollectionGroup,
  type SidebarSortDir,
  type SidebarTab,
  type SortScope,
} from "../../utils/sidebar/sidebarShared";
import {
  collectionGroupRows,
  defaultSort,
  normalizeSortPreference,
  sortCollectionGroups,
  sortMenu,
  type SidebarSortField,
  type SidebarSortPreference,
} from "../../utils/sidebar/sidebarSorts";
import { readJson, writeJson } from "../../utils/storage";
import { filterState } from "../../stores/filterState.svelte";

/** The library titles the app has loaded, which the sidebar lists. */
export type SidebarLibrary = {
  movies: MediaItemSummary[];
  shows: MediaItemSummary[];
  loading: boolean;
  error: string;
};

const SORT_KEYS: Record<SortScope, string> = {
  library: "overture_sidebar_sort",
  collections: "overture_collection_sort",
  groups: "overture_group_sort",
  overturedb: "overture_catalog_sort",
  tmdb: "overture_tmdb_sort",
};

function loadSortPreferences(scope: SortScope): Record<SidebarTab, SidebarSortPreference> {
  const load = (tab: SidebarTab) =>
    readJson(`${SORT_KEYS[scope]}_${tab}`, (stored) => normalizeSortPreference(stored, scope));
  return { movie: load("movie"), show: load("show") };
}

/**
 * What the sidebar lists, in the order it shows it: the titles, collections,
 * groups or catalog entries its scope, filters, search and sort choose.
 */
export class SidebarListing {
  readonly filter = new ListFilter(() => filterState.current);
  readonly catalog = this.filter.catalog;
  readonly collectionsQuery = createQuery(() => ({
    ...listCollectionsOptions(),
    enabled: settingsState.hasServers && uiState.sidebarSource === "library",
  }));
  readonly groupsQuery = createQuery(() => ({
    ...listCollectionGroupsOptions(),
    enabled: settingsState.hasServers && uiState.sidebarSource === "library",
  }));
  readonly catalogMovies = createQuery(() => ({
    ...listCatalogEntriesOptions({ query: { media_type: "movie" } }),
    enabled: this.catalog.browsable && uiState.sidebarSource === "overturedb",
  }));
  readonly catalogShows = createQuery(() => ({
    ...listCatalogEntriesOptions({ query: { media_type: "show" } }),
    enabled: this.catalog.browsable && uiState.sidebarSource === "overturedb",
  }));
  readonly catalogCollections = createQuery(() => ({
    ...listCatalogEntriesOptions({
      query: { media_type: "collection", posters: uiState.catalogPosters },
    }),
    enabled: this.catalog.browsable && uiState.sidebarSource === "overturedb",
  }));
  /** Items, collections, groups and the catalog each remember their sort per tab. */
  readonly #sortByScope = $state<Record<SortScope, Record<SidebarTab, SidebarSortPreference>>>({
    library: loadSortPreferences("library"),
    collections: loadSortPreferences("collections"),
    groups: loadSortPreferences("groups"),
    overturedb: loadSortPreferences("overturedb"),
    tmdb: loadSortPreferences("tmdb"),
  });

  private readonly library: () => SidebarLibrary;

  constructor(library: () => SidebarLibrary) {
    this.library = library;
  }

  readonly collections = $derived(this.collectionsQuery.data ?? []);
  readonly catalogQuery = $derived(
    uiState.sidebarMode === "collections"
      ? this.catalogCollections
      : uiState.sidebarTab === "show"
        ? this.catalogShows
        : this.catalogMovies,
  );
  /** A disabled query keeps its cached entries, which turning browsing off must not show. */
  readonly catalogEntries = $derived(this.catalog.browsable ? (this.catalogQuery.data ?? []) : []);
  readonly groupView = $derived(uiState.collectionListing === "groups");
  readonly currentGroup = $derived(this.groupView ? sidebarGroup() : null);
  /** The groups list sorts its groups; an open group its collections. */
  readonly sortScope = $derived<SortScope>(
    uiState.listScope === "collections" && this.groupView && this.currentGroup === null
      ? "groups"
      : uiState.listScope,
  );
  readonly sortFields = $derived(
    sortMenu(this.sortScope, {
      inGroup: this.groupView,
      plex: settingsState.hasServerType("plex"),
    }),
  );
  /** The chosen sort; one this list does not offer, such as Group inside a group, gives way to its default. */
  readonly sort = $derived.by<SidebarSortPreference>(() => {
    const chosen = this.#sortByScope[this.sortScope][uiState.sidebarTab];
    return this.sortFields.some((entry) => entry.value === chosen.field)
      ? chosen
      : defaultSort(this.sortFields);
  });
  readonly catalogRows = $derived(this.filter.keep("overturedb", this.catalogEntries, this.sort));
  readonly libraryItems = $derived.by(() =>
    uiState.sidebarTab === "movie" ? this.library().movies : this.library().shows,
  );
  readonly filteredItems = $derived(this.filter.keep("library", this.libraryItems, this.sort));
  readonly filteredCollections = $derived(
    this.filter.keep("collections", this.collections, this.sort),
  );
  readonly collectionGroups = $derived(
    sortCollectionGroups(
      collectionGroupRows(
        sidebarGroupNames(this.groupsQuery.data ?? [], this.filteredCollections),
        this.filteredCollections,
      ),
      this.sort.field,
      this.sort.dir,
    ),
  );
  /** Grouped, the top level lists groups alone, as every collection is in one. */
  readonly visibleCollections = $derived.by(() => {
    if (!this.groupView) return this.filteredCollections;
    const group = this.currentGroup;
    return group === null
      ? []
      : this.filteredCollections.filter((row) => inCollectionGroup(row, group));
  });

  /**
   * What the list shows and in which order: its scope, sort, filters and
   * search. Auto-advance starts its walk again when it changes.
   */
  readonly view = $derived(
    JSON.stringify([
      uiState.sidebarSource,
      uiState.sidebarMode,
      uiState.sidebarTab,
      this.sortScope,
      this.sort,
      this.currentGroup,
      filterState.current,
      uiState.searchQuery,
      uiState.searchField,
    ]),
  );

  /** The library titles listed, in order, which "Current sidebar items" operations act on. */
  readonly current = $derived.by(() => {
    const { loading, error } = this.library();
    return uiState.sidebarSource === "library" &&
      uiState.sidebarMode === "items" &&
      !uiState.searchingTmdb &&
      !loading &&
      !error
      ? { type: uiState.sidebarTab, itemIds: this.filteredItems.map((item) => item.id) }
      : null;
  });

  /** The collections listed, in order, which "Current sidebar items" operations act on. */
  readonly listedCollections = $derived(
    uiState.sidebarSource === "library" &&
      uiState.sidebarMode === "collections" &&
      this.collectionsQuery.isSuccess
      ? {
          type: uiState.sidebarTab,
          collectionIds: this.visibleCollections.map((row) => row.id),
        }
      : null,
  );

  /** The rows listed, in order, which auto-advance moves through. */
  readonly records = $derived<AdvanceRecord[]>(
    uiState.sidebarSource === "overturedb"
      ? this.catalogRows.map(catalogRowRecord)
      : uiState.sidebarMode === "collections"
        ? this.visibleCollections.map(collectionRecord)
        : this.filteredItems.map(itemRecord),
  );

  /** Choose this list's sort, kept per tab. */
  setSort = (field: SidebarSortField, dir: SidebarSortDir) => {
    this.#sortByScope[this.sortScope][uiState.sidebarTab] = { field, dir };
    writeJson(`${SORT_KEYS[this.sortScope]}_${uiState.sidebarTab}`, { field, dir });
  };
}
