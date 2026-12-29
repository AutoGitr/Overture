import { filterTests, type FilterContext, type FilterState } from "./sidebarFilters";
import { searchDef, type Matchers, type SidebarSearchField } from "./sidebarSearches";
import type { FilterScope, ScopeRows } from "./sidebarShared";
import { sortBy, type SidebarSortPreference } from "./sidebarSorts";

/** The rows of a list its filters and search keep, sorted. */
export function arrange<S extends FilterScope, T extends ScopeRows[S]>(
  rows: readonly T[],
  options: {
    context: FilterContext<S>;
    filters: FilterState;
    searchQuery: string;
    searchField: SidebarSearchField;
    sort: SidebarSortPreference;
  },
): T[] {
  const { scope } = options.context;
  const query = options.searchQuery.trim();
  const matchers: Matchers | undefined = searchDef(options.searchField);
  const matcher = query ? matchers?.[scope] : undefined;
  const tests = [
    ...filterTests(options.filters, options.context),
    ...(matcher ? [matcher(query)] : []),
  ];
  const kept = rows.filter((row) => tests.every((test) => test(row)));
  return sortBy(kept, scope, options.sort.field, options.sort.dir);
}
