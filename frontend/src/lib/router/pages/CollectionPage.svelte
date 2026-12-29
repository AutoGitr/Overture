<script lang="ts">
  import { createQuery } from "@tanstack/svelte-query";
  import {
    getCollectionOptions,
    listItemsOptions,
    listCollectionGroupsOptions,
    getTmdbCollectionOptions,
  } from "../../../generated/rest/@tanstack/svelte-query.gen";
  import CollectionManager from "../../components/collections/CollectionManager.svelte";
  import NewCollection from "../../components/collections/NewCollection.svelte";
  import DataStatus from "../../components/ui/DataStatus.svelte";
  import DetailEmpty from "../../components/detail/DetailEmpty.svelte";
  import { findCachedCollection } from "../../rest/cache";
  import { uiState } from "../../stores/uiState.svelte";
  import { preloadNext } from "../../features/autoAdvance";
  import { allLibraries } from "../../features/libraries.svelte";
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
  let configuring = $derived(collection !== null && routedCollectionView() === "configure");
  const movieItems = createQuery(() => ({
    ...listItemsOptions({ query: { media_type: "movie" } }),
    enabled: configuring,
  }));
  const showItems = createQuery(() => ({
    ...listItemsOptions({ query: { media_type: "show" } }),
    enabled: configuring,
  }));
  let libraryItems = $derived([
    ...(movieItems.data?.items ?? []),
    ...(showItems.data?.items ?? []),
  ]);
  const groupsQuery = createQuery(() => ({
    ...listCollectionGroupsOptions(),
    enabled: creating || configuring || collection?.managed === false,
  }));
  let groups = $derived((groupsQuery.data ?? []).map((group) => group.name));
  $effect(() => {
    uiState.mobileShowDetail = creating || collectionId !== null;
  });
  $effect(() => {
    if (collection) preloadNext();
  });
</script>

{#if collectionId}
  <DataStatus label="collection" query={collectionQuery} hasData={collection !== null} />
{/if}
{#if creating || configuring}
  <DataStatus label="libraries" query={libraries} />
  <DataStatus label="collection groups" query={groupsQuery} />
{/if}
{#if creating}
  {#if seedId}<DataStatus label="TMDB collection" query={seed} />{/if}
  {#key routedNewCollectionForm()}
    <NewCollection seed={seed.data ?? null} libraries={libraries.data ?? []} {groups} />
  {/key}
{:else if collection}
  {#if configuring}
    {#each [movieItems, showItems] as items (items)}
      <DataStatus label="library items" query={items} />
    {/each}
  {/if}
  {#key `${collectionId}:${collection.managed}`}
    <CollectionManager
      {collection}
      {detail}
      libraries={libraries.data ?? []}
      {groups}
      {libraryItems}
    />
  {/key}
{:else}<DetailEmpty />{/if}
