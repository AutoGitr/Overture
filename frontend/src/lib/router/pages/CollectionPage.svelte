<script lang="ts">
  import { createQuery } from "@tanstack/svelte-query";
  import {
    getCollectionOptions,
    listItemsOptions,
    listCollectionGroupsOptions,
    getTmdbCollectionOptions,
  } from "../../../generated/rest/@tanstack/svelte-query.gen";
  import CollectionManager from "../../components/collections/CollectionManager.svelte";
  import DataStatus from "../../components/ui/DataStatus.svelte";
  import DetailPanel from "../../components/detail/DetailPanel.svelte";
  import { findCachedCollection } from "../../rest/cache";
  import { settingsState } from "../../stores/settingsState.svelte";
  import { uiState } from "../../stores/uiState.svelte";
  import { cancelPendingAutoAdvance } from "../../features/autoAdvance";
  import { allLibraries } from "../../features/libraries.svelte";
  import { preloadNextCollection } from "../../features/recordAdvance";
  import {
    route,
    routedCollectionId,
    routedCollectionView,
    routedNewCollectionForm,
  } from "../routes";

  let creating = $derived(route.pathname.endsWith("/collections/new"));
  const libraries = allLibraries();
  let collectionId = $derived(routedCollectionId());
  const collectionQuery = createQuery(() => ({
    ...getCollectionOptions({ path: { collection_id: collectionId ?? 0 } }),
    enabled: collectionId !== null,
  }));
  let detail = $derived(collectionQuery.data?.id === collectionId ? collectionQuery.data : null);
  // The sidebar's row shows the collection, its images and art candidates at
  // once; its details follow.
  let collection = $derived(
    detail ??
      (collectionId === null || collectionQuery.isError
        ? null
        : (findCachedCollection(collectionId) ?? null)),
  );
  let seedId = $derived(creating ? Number(route.search.tmdb_id) || 0 : 0);
  const seed = createQuery(() => ({
    ...getTmdbCollectionOptions({ path: { collection_id: seedId } }),
    enabled: seedId > 0,
  }));
  let needsItems = $derived(
    creating || (collection !== null && routedCollectionView() === "configure"),
  );
  const movieItems = createQuery(() => ({
    ...listItemsOptions({ query: { media_type: "movie" } }),
    enabled: needsItems,
  }));
  const showItems = createQuery(() => ({
    ...listItemsOptions({ query: { media_type: "show" } }),
    enabled: needsItems,
  }));
  let libraryItems = $derived([
    ...(movieItems.data?.items ?? []),
    ...(showItems.data?.items ?? []),
  ]);
  const groupsQuery = createQuery(() => ({
    ...listCollectionGroupsOptions(),
    enabled:
      creating ||
      (collection !== null && (!collection.managed || routedCollectionView() === "configure")),
  }));
  let groups = $derived((groupsQuery.data ?? []).map((group) => group.name));
  $effect(() => {
    uiState.mobileShowDetail = creating || collectionId !== null;
  });
  $effect(() => {
    if (collection) preloadNextCollection(collection.id, settingsState.current);
  });
  $effect(() => {
    void route.pathname;
    return cancelPendingAutoAdvance;
  });
</script>

{#if collectionId}
  <DataStatus
    label="collection"
    error={collectionQuery.error}
    loading={collectionQuery.isFetching}
    hasData={collection !== null}
    onretry={async () => collectionQuery.refetch()}
  />
{/if}
{#if creating || collection}
  {#if creating || routedCollectionView() === "configure"}
    <DataStatus
      label="libraries"
      error={libraries.error}
      loading={libraries.isFetching}
      hasData={libraries.data !== undefined}
      onretry={async () => libraries.refetch()}
    />
    {#each [movieItems, showItems] as items (items)}
      <DataStatus
        label="library items"
        error={items.error}
        loading={items.isFetching}
        hasData={items.data !== undefined}
        onretry={async () => items.refetch()}
      />
    {/each}
    {#if seedId}<DataStatus
        label="TMDB collection"
        error={seed.error}
        loading={seed.isFetching}
        hasData={seed.data !== undefined}
        onretry={async () => seed.refetch()}
      />{/if}
    <DataStatus
      label="collection groups"
      error={groupsQuery.error}
      loading={groupsQuery.isFetching}
      hasData={groupsQuery.data !== undefined}
      onretry={async () => groupsQuery.refetch()}
    />
  {/if}
  {#key creating ? routedNewCollectionForm() : `${collectionId}:${collection?.managed}`}<CollectionManager
      {collection}
      {detail}
      seed={creating ? (seed.data ?? null) : null}
      libraries={libraries.data ?? []}
      {groups}
      {libraryItems}
    />{/key}
{:else}<DetailPanel />{/if}
