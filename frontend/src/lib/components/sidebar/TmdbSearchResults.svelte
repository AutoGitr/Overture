<script lang="ts">
  import { createQuery } from "@tanstack/svelte-query";
  import type { Snippet } from "svelte";
  import type { AssetMode } from "../../utils/artTypes";
  import {
    getTmdbCollectionOptions,
    searchTmdbOptions,
  } from "../../../generated/rest/@tanstack/svelte-query.gen";
  import type {
    CatalogEntryRow,
    MediaItemSummary,
    CollectionRead,
    TmdbCollectionResult,
    TmdbSearchBy,
    TmdbItemResult,
  } from "../../../generated/rest/types.gen";
  import {
    goToItem,
    goToItemArt,
    goToItemThemes,
    goToNewCollection,
    goToCollectionView,
    goToCatalogEntry,
    routedItem,
    searchParams,
    searchText,
  } from "../../router/routes";
  import { settingsState } from "../../stores/settingsState.svelte";
  import { downloadState } from "../../stores/downloadState.svelte";
  import { arrangeTmdbResults } from "../../utils/sidebar/sidebarDomain";
  import type { TmdbFilterKey, TmdbFilters } from "../../utils/sidebar/sidebarFilters";
  import {
    statusTone,
    type SidebarSortDir,
    type SidebarTab,
  } from "../../utils/sidebar/sidebarShared";
  import type { SidebarSortField } from "../../utils/sidebar/sidebarSorts";
  import { sidebarState, type AdvanceEntry } from "../../stores/sidebarState.svelte";
  import { debounced } from "../../utils/delayedFlag.svelte";
  import DataStatus from "../ui/DataStatus.svelte";
  import SidebarRow from "./SidebarRow.svelte";
  import SidebarGroupBrowser from "./SidebarGroupBrowser.svelte";
  import { remotePosterUrl } from "../../rest/artDisplay";
  import { catalogRowRecord, collectionRecord } from "../../features/recordAdvance";
  import type { AdvanceRecord } from "../../stores/sidebarState.svelte";

  let {
    query,
    tab,
    libraryItems,
    libraryRow,
    collections = [],
    catalogEntries,
    catalogRow,
    collectionsOnly = false,
    filters,
    filterKeys,
    by,
    sortField,
    sortDir,
    onOpen,
  }: {
    query: string;
    tab: SidebarTab;
    /** The tab's stored items; a result that is one of them shows as it. */
    libraryItems: MediaItemSummary[];
    libraryRow: Snippet<[MediaItemSummary, number, string]>;
    collections?: CollectionRead[];
    /** In the OvertureDB view: a result the catalog holds shows and opens as its entry. */
    catalogEntries?: CatalogEntryRow[];
    catalogRow?: Snippet<[CatalogEntryRow, number, string]>;
    collectionsOnly?: boolean;
    filters: TmdbFilters;
    filterKeys: readonly TmdbFilterKey[];
    /** What the search looks for: titles, or a person's, company's, keyword's or list's. */
    by: TmdbSearchBy;
    sortField: SidebarSortField;
    sortDir: SidebarSortDir;
    onOpen: (navigate: () => void) => void;
  } = $props();

  type Result = TmdbItemResult | TmdbCollectionResult;

  const PROMPTS: Record<TmdbSearchBy, string> = {
    title: "Search TMDB by title or ID",
    person: "Find a person's movies and shows",
    company: "Find a company's most popular titles",
    keyword: "Find the most popular titles with a keyword",
    list: "Open a public TMDB list by its ID or link",
  };

  const search = debounced(() => query.trim());
  const resultsQuery = createQuery(() => ({
    ...searchTmdbOptions({ query: { media_type: tab, query: search.current, by } }),
    enabled: search.current.length > 0,
  }));
  let foundGroups = $derived(
    resultsQuery.data?.results.filter(
      (row): row is TmdbCollectionResult => row.kind === "collection",
    ) ?? [],
  );
  let groups = $derived(arrange(foundGroups));
  let collection = $derived(
    searchText("tmdb_query") === search.current
      ? (foundGroups.find((group) => group.tmdb_id === Number(searchText("tmdb_collection"))) ??
          null)
      : null,
  );
  // A changed search closes the franchise opened from the last one: its URL
  // parameters go too, or navigation would carry them and the old search,
  // typed again, would reopen it.
  $effect(() => {
    const opened = searchText("tmdb_query");
    if (opened !== null && opened !== search.current) back();
  });
  const collectionQuery = createQuery(() => ({
    ...getTmdbCollectionOptions({ path: { collection_id: collection?.tmdb_id ?? 0 } }),
    enabled: collection !== null,
  }));
  let activeQuery = $derived(collection ? collectionQuery : resultsQuery);
  let rows = $derived(
    arrange<TmdbItemResult>(
      collection
        ? (collectionQuery.data?.items ?? [])
        : collectionsOnly
          ? []
          : (resultsQuery.data?.results.filter(
              (row): row is TmdbItemResult => row.kind === "item",
            ) ?? []),
    ),
  );

  function held(result: Result): Record<TmdbFilterKey, boolean> {
    if (result.kind === "collection") {
      return {
        library: !!storedCollection(result),
        overturedb: !!catalogEntry(result),
      };
    }
    return {
      library: result.existing_item_id !== null || !!storedItem(result),
      overturedb: result.catalog_entry_key !== null || !!catalogEntry(result),
    };
  }

  function arrange<T extends Result>(results: T[]): T[] {
    return arrangeTmdbResults({
      results,
      held,
      filters,
      keys: filterKeys,
      sortField,
      sortDir,
    });
  }
  // The library list is kept current (selections, sync, live events), while
  // a search result keeps the stored state from when it ran. Matching by TMDB
  // ID shows a title stored since then as its library row, badges included.
  let libraryByTmdbId = $derived(
    new Map(
      libraryItems.flatMap((item) =>
        item.tmdb_id === null ? [] : [[item.tmdb_id, item] as const],
      ),
    ),
  );

  function storedItem(result: Result): MediaItemSummary | undefined {
    return result.kind === "item" ? libraryByTmdbId.get(result.tmdb_id) : undefined;
  }

  let catalogByTmdbId = $derived(
    new Map(
      (catalogEntries ?? []).flatMap((entry) =>
        entry.tmdb_id === null ? [] : [[`${entry.media_type}:${entry.tmdb_id}`, entry] as const],
      ),
    ),
  );

  function catalogEntry(result: Result): CatalogEntryRow | undefined {
    const mediaType = result.kind === "collection" ? "collection" : result.media_type;
    return catalogByTmdbId.get(`${mediaType}:${result.tmdb_id}`);
  }

  // Auto-advance moves through the titles shown, as it does through library rows,
  // and through those that open as a collection or catalog entry as through records.
  let advanceResults = $derived(
    rows.flatMap((result): AdvanceEntry[] => {
      if (catalogEntry(result)) return [];
      const id = storedItem(result)?.id ?? result.existing_item_id;
      if (id !== null) return [{ kind: "item", id }];
      const { tmdb_id, title, media_type } = result;
      return [{ kind: "tmdb", tmdb_id, title, media_type }];
    }),
  );
  let advanceRecords = $derived(
    [...groups, ...rows].flatMap((result): AdvanceRecord[] => {
      const entry = catalogEntry(result);
      if (entry) return [catalogRowRecord(entry)];
      const stored = result.kind === "collection" && storedCollection(result);
      return stored ? [collectionRecord(stored)] : [];
    }),
  );
  $effect(() =>
    sidebarState.search({
      get results() {
        return advanceResults;
      },
      get records() {
        return advanceRecords;
      },
    }),
  );

  function storedCollection(result: TmdbCollectionResult): CollectionRead | undefined {
    return collections.find((row) => row.tmdb_collection_id === result.tmdb_id);
  }

  function isActive(result: Result): boolean {
    if (result.kind !== "item") return false;
    const open = routedItem();
    return result.existing_item_id === null
      ? open?.kind === "tmdb" && open.tmdbId === result.tmdb_id && tab === result.media_type
      : open?.kind === "item" && open.id === result.existing_item_id;
  }

  function select(result: Result) {
    if (result.kind === "collection") {
      searchParams.set("tmdb_query", search.current, { replace: true });
      searchParams.set("tmdb_collection", result.tmdb_id);
      return;
    }
    const entry = catalogEntry(result);
    if (entry) {
      onOpen(() => goToCatalogEntry(entry));
      return;
    }
    onOpen(() => void goToItem(titleOf(result)));
  }
  /** The title a result opens: the library's, when it held one as the search ran. */
  function titleOf(result: TmdbItemResult) {
    const { existing_item_id: id, title, media_type } = result;
    return id === null ? result : { id, title, media_type };
  }
  function openAssets(result: Result, mode: AssetMode) {
    const entry = catalogEntry(result);
    if (entry) {
      onOpen(() => goToCatalogEntry(entry, { mode, artSubTab: "poster", drillSeasonNum: null }));
      return;
    }
    if (result.kind === "item") {
      const title = titleOf(result);
      onOpen(() => (mode === "art" ? goToItemArt(title) : goToItemThemes(title)));
      return;
    }
    const existing = storedCollection(result);
    onOpen(() =>
      existing ? goToCollectionView(existing, mode) : goToNewCollection(result.tmdb_id),
    );
  }

  function back() {
    searchParams.delete("tmdb_collection");
    searchParams.delete("tmdb_query", undefined, { replace: true });
  }
</script>

<div class="tmdb-results">
  {#if search.current && resultsQuery.data?.matched && !collection}
    <p class="matched">Titles of <strong>{resultsQuery.data.matched}</strong></p>
  {/if}
  {#if search.current}
    <DataStatus
      label={collection ? "TMDB collection" : "TMDB results"}
      error={activeQuery.error}
      hasData={activeQuery.data !== undefined}
      loading={activeQuery.isFetching}
      onretry={async () => activeQuery.refetch()}
    />
  {/if}
  <div class="tmdb-list">
    <SidebarGroupBrowser
      groups={search.current ? groups : []}
      {rows}
      selected={collection}
      groupTitle={(group) => group.title}
      groupKey={(group) => String(group.tmdb_id)}
      groupPoster={remotePosterUrl}
      groupEntry={collectionRow}
      entry={itemRow}
      getKey={(item) => item.tmdb_id}
      posterUrl={remotePosterUrl}
      onback={back}
      loading={!!search.current && activeQuery.isPending}
      message={search.current
        ? activeQuery.isSuccess && rows.length === 0 && (collection || groups.length === 0)
          ? by === "title" || resultsQuery.data?.matched
            ? "No TMDB results"
            : `TMDB found no ${by} for that`
          : ""
        : PROMPTS[by]}
    />
  </div>
</div>

{#snippet collectionRow(result: TmdbCollectionResult, index: number, style: string)}
  {@render resultRow(result, index, style)}
{/snippet}
{#snippet itemRow(result: TmdbItemResult, index: number, style: string)}
  {const entry = $derived(catalogRow && catalogEntry(result))}
  {const stored = $derived(storedItem(result))}
  {#if catalogRow && entry}{@render catalogRow(
      entry,
      index,
      style,
    )}{:else if stored}{@render libraryRow(stored, index, style)}{:else}{@render resultRow(
      result,
      index,
      style,
    )}{/if}
{/snippet}
{#snippet resultRow(result: Result, index: number, style: string)}
  {const stored = $derived(result.kind === "collection" ? storedCollection(result) : undefined)}
  <SidebarRow
    {style}
    {index}
    active={isActive(result)}
    tmdbResult={result}
    hideTheme={result.kind === "collection" &&
      settingsState.current.collection_themes_unavailable !== null}
    artStatus={statusTone(stored?.art_status ?? "missing", false)}
    themeStatus={statusTone(
      stored?.assets.theme.status ?? "missing",
      !!stored && downloadState.isDownloadingCollection(stored.id),
    )}
    onSelect={() => select(result)}
    onOpenArt={() => openAssets(result, "art")}
    onOpenThemes={() => openAssets(result, "themes")}
  />
{/snippet}

<style>
  .matched {
    margin: 0;
    padding: var(--space-2) var(--space-3) 0;
    font-size: var(--text-sm);
    color: var(--text-secondary);
  }

  .tmdb-results {
    display: flex;
    flex-direction: column;
    height: 100%;
  }
  .tmdb-list {
    flex: 1;
    min-height: 0;
  }
</style>
