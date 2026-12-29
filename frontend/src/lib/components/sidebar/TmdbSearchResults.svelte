<script lang="ts">
  import { createQuery } from "@tanstack/svelte-query";
  import type { Snippet } from "svelte";
  import type { Slot } from "../../utils/artTypes";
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
    goToNewCollection,
    goToCollection,
    goToCatalogEntry,
    routedItem,
    searchParams,
    searchText,
  } from "../../router/routes";
  import { settingsState } from "../../stores/settingsState.svelte";
  import { downloadState } from "../../stores/downloadState.svelte";
  import { statusTone, type SidebarTab, type TmdbRow } from "../../utils/sidebar/sidebarShared";
  import { sidebarState } from "../../stores/sidebarState.svelte";
  import { debounced } from "../../utils/delayedFlag.svelte";
  import DataStatus from "../ui/DataStatus.svelte";
  import SidebarRow from "./SidebarRow.svelte";
  import SidebarGroupHeading from "./SidebarGroupHeading.svelte";
  import SidebarList from "./SidebarList.svelte";
  import { MEDIA_ICONS } from "../../utils/mediaIcons";
  import { remotePosterUrl } from "../../rest/artDisplay";
  import {
    catalogRowRecord,
    collectionRecord,
    itemRecord,
    tmdbRecord,
  } from "../../features/advanceRecords";
  import type { AdvanceRecord } from "../../stores/sidebarState.svelte";

  let {
    query,
    tab,
    libraryItems,
    libraryRow,
    collections,
    catalogEntries,
    catalogRow,
    collectionsOnly = false,
    arrange,
    by,
    onOpen,
  }: {
    query: string;
    tab: SidebarTab;
    /** The tab's stored items; a result that is one of them shows as it. */
    libraryItems: MediaItemSummary[];
    libraryRow: Snippet<[MediaItemSummary, number, string]>;
    /** The library's collections; none in the OvertureDB view. */
    collections: CollectionRead[];
    /** In the OvertureDB view: a result the catalog holds shows and opens as its entry. */
    catalogEntries: CatalogEntryRow[];
    catalogRow: Snippet<[CatalogEntryRow, number, string]>;
    collectionsOnly?: boolean;
    /** The results the filters keep, sorted. */
    arrange: <T extends TmdbRow>(results: T[]) => T[];
    /** What the search looks for: titles, or a person's, company's, keyword's or list's. */
    by: TmdbSearchBy;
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
  /** What is listed: the open franchise's titles, or the franchises found and then the titles. */
  let results = $derived<Result[]>(
    collection
      ? listed(collectionQuery.data?.items ?? [])
      : [
          ...listed(foundGroups),
          ...listed(
            collectionsOnly
              ? []
              : (resultsQuery.data?.results.filter((row) => row.kind === "item") ?? []),
          ),
        ],
  );

  /** Whether the library and OvertureDB hold a result. */
  function held(result: Result): Pick<TmdbRow, "in_library" | "in_overturedb"> {
    if (result.kind === "collection") {
      return { in_library: !!storedCollection(result), in_overturedb: !!catalogEntry(result) };
    }
    return {
      in_library: result.existing_item_id !== null || !!storedItem(result),
      in_overturedb: result.catalog_entry_key !== null || !!catalogEntry(result),
    };
  }

  function listed<T extends Result>(rows: T[]): T[] {
    const found = rows.map((result, rank) => ({
      result,
      rank,
      title: result.title,
      year: "year" in result ? result.year : null,
      ...held(result),
    }));
    return arrange(found).map(({ result }) => result);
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

  function storedItem(result: TmdbItemResult): MediaItemSummary | undefined {
    return libraryByTmdbId.get(result.tmdb_id);
  }

  let catalogByTmdbId = $derived(
    new Map(
      catalogEntries.flatMap((entry) =>
        entry.tmdb_id === null ? [] : [[`${entry.media_type}:${entry.tmdb_id}`, entry] as const],
      ),
    ),
  );

  function catalogEntry(result: Result): CatalogEntryRow | undefined {
    const mediaType = result.kind === "collection" ? "collection" : result.media_type;
    return catalogByTmdbId.get(`${mediaType}:${result.tmdb_id}`);
  }

  // Auto-advance moves through the results shown, each as what it opens.
  let records = $derived(
    results.flatMap((result): AdvanceRecord[] => {
      const entry = catalogEntry(result);
      if (entry) return [catalogRowRecord(entry)];
      if (result.kind === "collection") {
        const stored = storedCollection(result);
        return stored ? [collectionRecord(stored)] : [];
      }
      const stored = storedItem(result);
      return [stored ? itemRecord(stored) : tmdbRecord(result)];
    }),
  );
  $effect(() =>
    sidebarState.search({
      get records() {
        return records;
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
    onOpen(() => void goToItem(titleOf(result)));
  }
  /** The title a result opens: the library's, when it held one as the search ran. */
  function titleOf(result: TmdbItemResult) {
    const { existing_item_id: id, title, media_type } = result;
    return id === null ? result : { id, title, media_type };
  }
  function openAssets(result: Result, slot: Slot) {
    const entry = catalogEntry(result);
    if (entry) {
      onOpen(() => goToCatalogEntry(entry, slot));
      return;
    }
    if (result.kind === "item") {
      onOpen(() => void goToItem(titleOf(result), slot));
      return;
    }
    const existing = storedCollection(result);
    onOpen(() => (existing ? goToCollection(existing, slot) : goToNewCollection(result.tmdb_id)));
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
    <DataStatus label={collection ? "TMDB collection" : "TMDB results"} query={activeQuery} />
  {/if}
  {#if collection}
    <SidebarGroupHeading title={collection.title} onback={back} />
  {/if}
  {#key collection?.tmdb_id}
    <SidebarList
      rows={results}
      scrollOffset={0}
      getKey={(result) => `${result.kind}:${result.tmdb_id}`}
      posterUrl={remotePosterUrl}
      entry={resultRow}
      loading={!!search.current && activeQuery.isPending}
      message={search.current
        ? activeQuery.isSuccess && results.length === 0
          ? by === "title" || resultsQuery.data?.matched
            ? "No TMDB results"
            : `TMDB found no ${by} for that`
          : ""
        : PROMPTS[by]}
    />
  {/key}
</div>

{#snippet resultRow(result: Result, index: number, style: string)}
  {const entry = $derived(result.kind === "item" ? catalogEntry(result) : undefined)}
  {const item = $derived(result.kind === "item" ? storedItem(result) : undefined)}
  {#if entry}
    {@render catalogRow(entry, index, style)}
  {:else if item}
    {@render libraryRow(item, index, style)}
  {:else}
    {const isCollection = $derived(result.kind === "collection")}
    {const title = $derived(isCollection ? `Collection: ${result.title}` : result.title)}
    {const stored = $derived(result.kind === "collection" ? storedCollection(result) : undefined)}
    <SidebarRow
      {style}
      {index}
      active={isActive(result)}
      {title}
      label={isCollection ? `Open ${title}` : `Select ${title}`}
      meta={result.kind === "item" ? result.year : null}
      icon={MEDIA_ICONS[result.kind === "item" ? result.media_type : "collection"]}
      src={remotePosterUrl(result)}
      artStatus={statusTone(stored?.art_status ?? "missing", false)}
      themeStatus={isCollection && settingsState.current.collection_themes_unavailable !== null
        ? null
        : statusTone(
            stored?.assets.theme.status ?? "missing",
            !!stored && downloadState.isDownloadingCollection(stored.id),
          )}
      onSelect={() => select(result)}
      onOpenArt={() => openAssets(result, "poster")}
      onOpenThemes={() => openAssets(result, "theme")}
    />
  {/if}
{/snippet}

<style>
  .matched {
    padding: var(--space-2) var(--space-3) 0;
    font-size: var(--text-sm);
    color: var(--text-secondary);
  }

  .tmdb-results {
    display: flex;
    flex-direction: column;
    flex: 1;
    min-height: 0;
  }
</style>
