import { settingsState } from "../../stores/settingsState.svelte";
import { uiState } from "../../stores/uiState.svelte";
import { arrange } from "../../utils/sidebar/sidebarDomain";
import {
  filterTests,
  type FilterContext,
  type FilterState,
} from "../../utils/sidebar/sidebarFilters";
import type { FilterScope, ScopeRows } from "../../utils/sidebar/sidebarShared";
import type { SidebarSortPreference } from "../../utils/sidebar/sidebarSorts";
import { CatalogBrowsing } from "../catalog/catalogBrowsing.svelte";
import { CollectionMembers } from "../collections/collectionMembers.svelte";
import { CustomFilterMatch } from "./customFilterMatch.svelte";

const BY_TITLE: SidebarSortPreference = { field: "title", dir: "asc" };

/**
 * What a set of filters does to the list the sidebar shows. Create it during
 * component initialisation.
 */
export class ListFilter {
  readonly catalog = new CatalogBrowsing();
  readonly #filters;
  readonly #customFilter;
  readonly #members;

  constructor(filters: () => FilterState) {
    this.#filters = filters;
    this.#customFilter = new CustomFilterMatch(() => ({
      mediaType: uiState.sidebarTab,
      filterId: filters().customFilter,
    }));
    this.#members = new CollectionMembers(() => filters().collectionId);
  }

  /** What the list is like, which decides the filters it has. */
  readonly context = $derived.by((): FilterContext => ({
    scope: uiState.listScope,
    source: uiState.sidebarSource,
    mode: uiState.sidebarMode,
    tab: uiState.sidebarTab,
    catalogEnabled: this.catalog.enabled,
    plex: settingsState.hasServerType("plex"),
    hasServers: settingsState.hasServers,
    members: this.#members.ids,
    customFilter: this.#customFilter.predicate,
  }));

  /** How many of the filters narrow the list. */
  readonly count = $derived.by(() => filterTests(this.#filters(), this.context).length);

  /** The *rows* of the list *scope* that the filters and the search keep, sorted. */
  keep<S extends FilterScope, T extends ScopeRows[S]>(
    scope: S,
    rows: readonly T[],
    sort: SidebarSortPreference = BY_TITLE,
  ): T[] {
    return arrange<S, T>(rows, {
      context: { ...this.context, scope },
      filters: this.#filters(),
      searchQuery: uiState.searchQuery,
      searchField: uiState.searchField,
      sort,
    });
  }
}
