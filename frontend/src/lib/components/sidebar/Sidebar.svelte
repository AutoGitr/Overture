<script lang="ts">
  import LayersPlus from "@lucide/svelte/icons/layers-plus";
  import {
    getCatalogEntryOptions,
    getCollectionOptions,
  } from "../../../generated/rest/@tanstack/svelte-query.gen";
  import type {
    CatalogEntryRow,
    CollectionRead,
    MediaItemSummary,
  } from "../../../generated/rest/types.gen";
  import {
    goToCatalogEntry,
    routedCatalogEntry,
    goToCollection,
    goToNewCollection,
    sidebarGroup,
    openSidebarGroup,
    goToCollectionsList,
    goToGroup,
    routedGroup,
    goToItem,
    routedCollectionId,
    routedItemId,
  } from "../../router/routes";
  import { downloadState } from "../../stores/downloadState.svelte";
  import { sidebarState } from "../../stores/sidebarState.svelte";
  import { settingsState } from "../../stores/settingsState.svelte";
  import { uiState } from "../../stores/uiState.svelte";
  import {
    catalogLocalArtUrl,
    collectionArtDisplayUrl,
    collectionDetailImageUrls,
    collectionPosterOriginalUrl,
    itemArtDisplayUrl,
    itemDetailImageUrls,
    itemPosterOriginalUrl,
    remotePosterUrl,
  } from "../../rest/artDisplay";
  import { queryClient } from "../../rest/queryClient";
  import { preloadImages } from "../../utils/sidebar/imagePreload";
  import { prefetchItemPage } from "../../features/itemPrefetch";
  import { SidebarListing } from "../../features/sidebar/sidebarListing.svelte";
  import { searchFieldOptions, searchPlaceholder } from "../../utils/sidebar/sidebarSearches";
  import { MEDIA_ICONS } from "../../utils/mediaIcons";
  import {
    catalogStatus,
    sidebarGroupNames,
    statusTone,
    type CollectionGroupRow,
  } from "../../utils/sidebar/sidebarShared";
  import { UNMANAGED_GROUP } from "../../../generated/settings";
  import { amount, readJson, writeJson } from "../../utils/storage";
  import DataStatus from "../ui/DataStatus.svelte";
  import SidebarControls from "./SidebarControls.svelte";
  import SidebarGroupHeading from "./SidebarGroupHeading.svelte";
  import SidebarGroupRow from "./SidebarGroupRow.svelte";
  import SidebarList from "./SidebarList.svelte";
  import SidebarRow from "./SidebarRow.svelte";
  import SidebarTabs from "./SidebarTabs.svelte";
  import TmdbSearchResults from "./TmdbSearchResults.svelte";
  import { filterState } from "../../stores/filterState.svelte";

  let {
    loading = false,
    error = "",
    movies = [],
    shows = [],
  }: {
    loading?: boolean;
    error?: string;
    movies?: MediaItemSummary[];
    shows?: MediaItemSummary[];
  } = $props();

  // A row's page opens with its details and images in place when they are
  // fetched as the pointer rests on it; the page reports a failure itself.
  function prefetchItem(item: MediaItemSummary) {
    prefetchItemPage(item.id, settingsState.initial_slot);
    preloadImages(itemDetailImageUrls(item, settingsState.show_background_image), "hover");
  }

  function prefetchCollection(collection: CollectionRead) {
    queryClient
      .query(getCollectionOptions({ path: { collection_id: collection.id } }))
      .catch(() => {});
    preloadImages(
      collectionDetailImageUrls(collection, settingsState.show_background_image),
      "hover",
    );
  }

  function prefetchCatalogEntry(entry: CatalogEntryRow) {
    const path = { media_type: entry.media_type, entry_key: entry.entry_key };
    queryClient.query(getCatalogEntryOptions({ path })).catch(() => {});
  }

  const listing = new SidebarListing(() => ({ movies, shows, loading, error }));
  $effect(() => sidebarState.show(listing));
  let {
    filter,
    collectionsQuery,
    groupsQuery,
    catalogMovies,
    catalogShows,
    catalogCollections,
    collections,
    catalogQuery,
    catalogEntries,
    groupView,
    currentGroup,
    sortFields,
    sort,
    catalogRows,
    libraryItems,
    filteredItems,
    filteredCollections,
    collectionGroups,
    visibleCollections,
  } = $derived(listing);

  let section = $derived(uiState.sidebarSection);
  $effect(() => uiState.followSection());

  function openDetail(navigate: () => void) {
    uiState.mobileShowDetail = true;
    navigate();
  }

  /** Each tab and mode keeps its own place in the list for the session. */
  let scrollKey = $derived.by(() => {
    if (uiState.sidebarMode !== "collections") return `overture_sidebar_scroll:${section}`;
    const key = `overture_sidebar_scroll:${section}:${uiState.collectionListing}`;
    const group = uiState.collectionListing === "groups" ? sidebarGroup() : null;
    return group ? `${key}:${group}` : key;
  });
  /**
   * Where the list was left, read as a list mounts: storage is not reactive,
   * so a value derived once would send a list remounted after a search back
   * to where the tab was first opened.
   */
  function savedScroll(): number {
    return readJson(scrollKey, amount(0), "session");
  }
  /** The pending write of the offset; scrolling writes at most every 200 ms. */
  let scrollSave: ReturnType<typeof setTimeout> | undefined;

  function rememberScroll({ target }: Event) {
    // TMDB results are not the list the key keeps a place in.
    if (searchingTmdb || !(target instanceof Element)) return;
    clearTimeout(scrollSave);
    const key = scrollKey;
    scrollSave = setTimeout(() => writeJson(key, target.scrollTop, "session"), 200);
  }

  let searchingTmdb = $derived(uiState.searchingTmdb);

  let itemsMessage = $derived(
    error || (filteredItems.length === 0 && !loading ? "No items found" : ""),
  );
  let collectionsLoading = $derived(collectionsQuery.isFetching && !collectionsQuery.data);
  let collectionsMessage = $derived(
    collectionsQuery.isError && !collectionsQuery.data
      ? "Collections unavailable"
      : collectionsQuery.data &&
          visibleCollections.length === 0 &&
          (!groupView || currentGroup !== null || collectionGroups.length === 0)
        ? "No collections found"
        : "",
  );
</script>

{#snippet libraryRow(item: MediaItemSummary, index: number, style: string)}
  <SidebarRow
    {style}
    {index}
    active={routedItemId() === item.id}
    title={item.title}
    label="Select {item.title}"
    meta={item.year}
    icon={MEDIA_ICONS[item.media_type]}
    src={itemArtDisplayUrl(item, "poster")}
    posterHref={itemPosterOriginalUrl(item)}
    unmonitored={!item.monitored}
    artStatus={statusTone(item.art_status, downloadState.isDownloading(item.id, "art"))}
    themeStatus={statusTone(
      item.assets.theme.status,
      downloadState.isDownloading(item.id, "theme"),
    )}
    onSelect={() => openDetail(() => void goToItem(item))}
    onOpenArt={() => openDetail(() => void goToItem(item, "poster"))}
    onOpenThemes={() => openDetail(() => void goToItem(item, "theme"))}
    onPrefetch={() => prefetchItem(item)}
  />
{/snippet}

{#snippet collectionRow(collection: CollectionRead, index: number, style: string)}
  <SidebarRow
    {style}
    {index}
    active={routedCollectionId() === collection.id}
    title={collection.title}
    label="Select collection {collection.title}"
    meta={collection.media_types.length > 1
      ? `${collection.child_count} items, movies and shows`
      : `${collection.child_count} items`}
    icon={MEDIA_ICONS.collection}
    src={collectionArtDisplayUrl(collection, "poster")}
    posterHref={collectionPosterOriginalUrl(collection)}
    smart={collection.kind === "smart"}
    unmonitored={!collection.monitored}
    artStatus={statusTone(collection.art_status, false)}
    themeStatus={settingsState.current.collection_themes_unavailable === null
      ? statusTone(
          collection.assets.theme.status,
          downloadState.isDownloadingCollection(collection.id),
        )
      : null}
    onSelect={() => openDetail(() => goToCollection(collection))}
    onOpenArt={() => openDetail(() => goToCollection(collection, "poster"))}
    onOpenThemes={() => openDetail(() => goToCollection(collection, "theme"))}
    onPrefetch={() => prefetchCollection(collection)}
  />
{/snippet}

{#snippet catalogRow(entry: CatalogEntryRow, index: number, style: string)}
  {const tones = $derived(catalogStatus(entry))}
  <SidebarRow
    {style}
    {index}
    active={routedCatalogEntry()?.entry_key === entry.entry_key}
    title={entry.title}
    label="Select {entry.title}"
    meta={entry.year}
    icon={MEDIA_ICONS[entry.media_type]}
    src={catalogLocalArtUrl(entry, entry.poster_url, "poster") ?? remotePosterUrl(entry)}
    posterHref={entry.poster_url}
    draft={entry.has_draft}
    artStatus={tones.art}
    themeStatus={tones.theme}
    onSelect={() => openDetail(() => goToCatalogEntry(entry))}
    onOpenArt={() => openDetail(() => goToCatalogEntry(entry, "poster"))}
    onOpenThemes={() => openDetail(() => goToCatalogEntry(entry, "theme"))}
    onPrefetch={() => prefetchCatalogEntry(entry)}
  />
{/snippet}

{#snippet collectionGroupRow(group: CollectionGroupRow, _index: number, style: string)}
  <SidebarGroupRow
    title={group.title}
    count={group.collections}
    {style}
    locked={group.title === UNMANAGED_GROUP}
    onselect={() =>
      // Unmanaged gathers what Overture does not manage, so it has no page.
      // On a phone the sidebar stays in front, listing the group's collections.
      group.title === UNMANAGED_GROUP ? openSidebarGroup(group.title) : goToGroup(group.title)}
  />
{/snippet}

<aside class={["sidebar", { "detail-shown": uiState.mobileShowDetail }]}>
  <SidebarTabs
    totalMovies={uiState.sidebarSource === "overturedb"
      ? (catalogMovies.data?.length ?? 0)
      : movies.length}
    totalShows={uiState.sidebarSource === "overturedb"
      ? (catalogShows.data?.length ?? 0)
      : shows.length}
    totalCollections={uiState.sidebarSource === "overturedb"
      ? (catalogCollections.data?.length ?? 0)
      : groupView
        ? sidebarGroupNames(groupsQuery.data ?? [], collections).length
        : collections.length}
  />

  <SidebarControls
    searchFields={searchFieldOptions(
      uiState.sidebarSource,
      uiState.sidebarMode,
      uiState.sidebarTab,
      settingsState.current.tmdb_configured,
    )}
    placeholder={searchPlaceholder(
      uiState.sidebarMode,
      uiState.sidebarTab,
      uiState.searchField,
      uiState.sidebarSource === "overturedb"
        ? catalogRows.length
        : uiState.sidebarMode === "collections"
          ? filteredCollections.length
          : filteredItems.length,
    )}
    {sortFields}
    filtersOpen={uiState.openPopup === "filters"}
    activeFilters={filter.count}
    onResetFilters={() => filterState.clear()}
    searchQuery={uiState.searchQuery}
    searchField={uiState.searchField}
    sortField={sort.field}
    sortDir={sort.dir}
    onOpenFilters={() => uiState.openPopupByName("filters")}
    onSearchQueryChange={(value) => {
      uiState.searchQuery = value;
    }}
    onSearchFieldChange={(field) => {
      uiState.searchField = field;
      uiState.searchQuery = "";
    }}
    onSetSort={listing.setSort}
  />

  {#if uiState.sidebarSource === "library" && uiState.sidebarMode === "collections" && settingsState.hasServers}
    <div class="collection-actions">
      <button
        type="button"
        class="btn btn-secondary btn-sm"
        aria-label="Create collection"
        title="Create collection"
        onclick={() => openDetail(() => goToNewCollection())}><LayersPlus size={14} />Create</button
      >
    </div>
  {/if}
  {#if uiState.sidebarSource === "library" && uiState.sidebarMode === "collections" && collectionsQuery.isError}
    <DataStatus label="collections" query={collectionsQuery} />
  {/if}

  <div class="sidebar-list" onscrollcapture={rememberScroll}>
    {#key scrollKey}
      {#if uiState.tmdbSearchBy}
        {const inCatalog = $derived(uiState.sidebarSource === "overturedb")}
        <TmdbSearchResults
          query={uiState.searchQuery}
          tab={uiState.sidebarTab}
          libraryItems={inCatalog ? [] : libraryItems}
          {libraryRow}
          collections={inCatalog ? [] : collections}
          catalogEntries={inCatalog ? catalogEntries : []}
          {catalogRow}
          collectionsOnly={uiState.sidebarMode === "collections"}
          arrange={(results) => filter.keep("tmdb", results, sort)}
          by={uiState.tmdbSearchBy}
          onOpen={openDetail}
        />
      {:else if uiState.sidebarSource === "overturedb"}
        <DataStatus label="catalog" query={catalogQuery} />
        <SidebarList
          rows={catalogRows}
          loading={catalogQuery.isPending}
          message={catalogQuery.data && catalogRows.length === 0 ? "No catalog entries found" : ""}
          scrollOffset={savedScroll()}
          getKey={(entry) => entry.entry_key}
          posterUrl={remotePosterUrl}
          entry={catalogRow}
        />
      {:else if uiState.sidebarMode === "items"}
        <SidebarList
          rows={filteredItems}
          loading={loading && filteredItems.length === 0}
          message={itemsMessage}
          scrollOffset={savedScroll()}
          getKey={(item) => item.id}
          posterUrl={(item) => itemArtDisplayUrl(item, "poster")}
          entry={libraryRow}
        />
      {:else if groupView && currentGroup === null}
        <SidebarList
          rows={collectionGroups}
          loading={collectionsLoading}
          message={collectionsMessage}
          scrollOffset={savedScroll()}
          getKey={(group) => group.title}
          posterUrl={() => null}
          entry={collectionGroupRow}
        />
      {:else}
        {#if currentGroup !== null}
          <SidebarGroupHeading
            title={currentGroup}
            onback={() => (routedGroup() === null ? openSidebarGroup(null) : goToCollectionsList())}
            onopen={currentGroup === UNMANAGED_GROUP
              ? null
              : () => openDetail(() => goToGroup(currentGroup))}
          />
        {/if}
        <SidebarList
          rows={visibleCollections}
          loading={collectionsLoading}
          message={collectionsMessage}
          scrollOffset={savedScroll()}
          getKey={(collection) => collection.id}
          posterUrl={(collection) => collectionArtDisplayUrl(collection, "poster")}
          entry={collectionRow}
        />
      {/if}
    {/key}
  </div>
</aside>

<style>
  .collection-actions {
    display: grid;
    grid-template-columns: minmax(0, 1fr);
    gap: var(--space-2);
    padding: var(--space-2);
  }
  .collection-actions .btn {
    min-width: 0;
  }
  .sidebar {
    width: var(--sidebar-width);
    min-width: var(--sidebar-width);
    flex-shrink: 0;
    display: flex;
    flex-direction: column;
    background: var(--bg-primary);
    border-right: var(--border-subtle);
    overflow: hidden;
  }

  .sidebar-list {
    display: flex;
    flex-direction: column;
    flex: 1;
    min-height: 0;
    overflow: hidden;
  }

  @media (max-width: 768px), (max-height: 500px) and (pointer: coarse) {
    .sidebar {
      width: 100%;
      min-width: 0;
      padding-bottom: var(--safe-area-bottom);
    }

    .detail-shown {
      display: none;
    }
  }
</style>
