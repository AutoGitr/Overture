import type { QueryKey } from "@tanstack/svelte-query";
import {
  getItemOptions,
  getCollectionOptions,
  getCatalogEntryOptions,
  getCatalogItemIssueQueryKey,
  getSeasonsOptions,
} from "../../generated/rest/@tanstack/svelte-query.gen";
import type {
  ApiTag,
  CatalogEntryDetail,
  CatalogMediaType,
  CollectionDetail,
  CollectionPosterStyle,
  CollectionRead,
  ItemsMonitored,
  MediaItemListResponse,
  MediaItemRead,
  MediaItemSummary,
} from "../../generated/rest/types.gen";
import { queryClient, queryOperationId } from "./queryClient";

export type CatalogTarget = { media_type: CatalogMediaType; entry_key: string };

type TaggedQueryKey = readonly [
  {
    _id?: string;
    tags?: readonly string[];
    path?: { item_id?: number };
    query?: {
      media_type?: string | null;
      artwork_source?: string;
      posters?: CollectionPosterStyle;
    };
  },
];

function isTaggedQuery(queryKey: readonly unknown[], id: string): queryKey is TaggedQueryKey {
  return queryOperationId(queryKey) === id;
}

/** Every cached response of the operation *id*, with its key. */
function cachedResponses<T>(id: string) {
  return queryClient.getQueriesData<T>({
    predicate: ({ queryKey }) => isTaggedQuery(queryKey, id),
  });
}

/**
 * Mark the one query *queryKey* names stale; a mounted view refetches it. The
 * client hashes the key once for every query it holds to find this one, so a
 * burst of updates asks only for what is cached.
 */
async function invalidateQuery(queryKey: QueryKey): Promise<void> {
  if (!queryClient.getQueryState(queryKey)) return;
  await queryClient.invalidateQueries({ queryKey, exact: true });
}

/** Whether a patch added an item to some cached library list, and whether it took one out. */
type ListChanges = { added: boolean; removed: boolean };

function patchLibraryQueries(
  update: (response: MediaItemListResponse, queryKey: TaggedQueryKey) => MediaItemListResponse,
): ListChanges {
  const changes = { added: false, removed: false };
  for (const [queryKey, response] of cachedResponses<MediaItemListResponse>("listItems")) {
    if (!(response && isTaggedQuery(queryKey, "listItems"))) {
      continue;
    }

    const patched = update(response, queryKey);
    changes.added ||= patched.items.length > response.items.length;
    changes.removed ||= patched.items.length < response.items.length;
    queryClient.setQueryData(queryKey, patched);
  }
  return changes;
}

/** TMDB answers that name the stored item of each title. */
const TMDB_MATCH_OPERATIONS = ["searchTmdb", "getTmdbCollection", "getTmdbItem"];

/**
 * TMDB answers name the stored item of each title, so they go out of date
 * whenever an item is stored or removed. Mark them stale, so the next look at
 * a title re-checks it, and refresh the results on show. An open title is not
 * refetched: its own first selection switches the view to the stored item.
 */
function outdateTmdbMatches(): void {
  void queryClient.invalidateQueries({
    predicate: ({ queryKey }) => TMDB_MATCH_OPERATIONS.some((id) => isTaggedQuery(queryKey, id)),
    refetchType: "none",
  });
  void queryClient.refetchQueries({
    predicate: ({ queryKey }) =>
      isTaggedQuery(queryKey, "searchTmdb") || isTaggedQuery(queryKey, "getTmdbCollection"),
    type: "active",
  });
}

export function upsertLibraryItem(item: MediaItemRead): void {
  if (item.server_removed_at) {
    removeLibraryItems([item.id]);
    return;
  }

  const { added } = patchLibraryQueries((response, queryKey) => {
    const index = response.items.findIndex((current) => current.id === item.id);
    const listType = queryKey[0].query?.media_type;
    const belongs = !listType || listType === item.media_type;
    if (index === -1) return belongs ? { items: [...response.items, item] } : response;
    return {
      items: belongs ? response.items.with(index, item) : response.items.toSpliced(index, 1),
    };
  });

  // The open item follows this query, so its detail view updates from here too.
  queryClient.setQueryData(getItemOptions({ path: { item_id: item.id } }).queryKey, item);
  // The issue contributing the item carries its selections.
  void invalidateQuery(getCatalogItemIssueQueryKey({ path: { item_id: item.id } }));
  if (added) outdateTmdbMatches();
}

const isAbout = (queryKey: readonly unknown[], id: string, itemIds: ReadonlySet<unknown>) =>
  isTaggedQuery(queryKey, id) && itemIds.has(queryKey[0].path?.item_id);

export function removeLibraryItems(itemIds: readonly number[]): void {
  const ids = new Set(itemIds);
  const { removed } = patchLibraryQueries((response) => ({
    items: response.items.filter((item) => !ids.has(item.id)),
  }));
  if (removed) outdateTmdbMatches();
  queryClient.removeQueries({
    predicate: ({ queryKey }) =>
      isAbout(queryKey, "getItem", ids) || isAbout(queryKey, "getSeasons", ids),
  });
}

export function setLibraryItemsMonitored({ item_ids, monitored }: ItemsMonitored): void {
  const ids = new Set(item_ids);
  patchLibraryQueries((response) => ({
    items: response.items.map((item) => (ids.has(item.id) ? { ...item, monitored } : item)),
  }));
  queryClient.setQueriesData<MediaItemRead>(
    { predicate: ({ queryKey }) => isAbout(queryKey, "getItem", ids) },
    (item) => (item ? { ...item, monitored } : item),
  );
}

export function findCachedLibraryItem(itemId: number): MediaItemSummary | undefined {
  for (const [, response] of cachedResponses<MediaItemListResponse>("listItems")) {
    const item = response?.items.find((current) => current.id === itemId);
    if (item) return item;
  }
  return undefined;
}

export function findCachedCollection(collectionId: number): CollectionRead | undefined {
  for (const [, collections] of cachedResponses<CollectionRead[]>("listCollections")) {
    const collection = collections?.find((current) => current.id === collectionId);
    if (collection) return collection;
  }
  return undefined;
}

/** Mark an item's seasons stale; mounted views refetch themselves. */
export async function invalidateSeasons(itemId: number | string): Promise<void> {
  await invalidateQuery(getSeasonsOptions({ path: { item_id: Number(itemId) } }).queryKey);
}

/** Re-read which images each Set shown has selected; Sets overlap in the slots they fill. */
export async function invalidateArtSets(): Promise<void> {
  return queryClient.invalidateQueries({
    predicate: ({ queryKey }) =>
      isTaggedQuery(queryKey, "getArtSet") || isTaggedQuery(queryKey, "getCollectionArtSet"),
  });
}

export function storeCollectionDetail(collection: CollectionDetail): void {
  queryClient.setQueryData(
    getCollectionOptions({ path: { collection_id: collection.id } }).queryKey,
    collection,
  );
}

/** Drop every group's settings, so a form of one starts from what is saved now. */
export function forgetGroupPolicies(): void {
  queryClient.removeQueries({
    predicate: ({ queryKey }) => isTaggedQuery(queryKey, "getCollectionGroupPolicy"),
  });
}

export function storeCatalogDetail(target: CatalogTarget, detail: CatalogEntryDetail): void {
  queryClient.setQueriesData<CatalogEntryDetail>(
    { predicate: ({ queryKey }) => isTaggedQuery(queryKey, "getCatalogEntry") },
    (current) =>
      current?.entry.media_type === detail.entry.media_type &&
      current.entry_key === detail.entry_key
        ? detail
        : current,
  );
  queryClient.setQueryData(getCatalogEntryOptions({ path: target }).queryKey, detail);
  void queryClient.invalidateQueries({
    predicate: ({ queryKey }) =>
      isTaggedQuery(queryKey, "listCatalogEntries") ||
      isTaggedQuery(queryKey, "getCatalogCounts") ||
      (isTaggedQuery(queryKey, "getTmdbCollection") &&
        queryKey[0].query?.artwork_source === "overturedb"),
  });
}

/**
 * Re-read what shows which collections hold a title: each title's detail and
 * library filter matches. The library lists hold no collection data, so a
 * collection change never reads every title again.
 */
export async function invalidateCollectionLinks(): Promise<void> {
  return queryClient.invalidateQueries({
    predicate: ({ queryKey }) =>
      isTaggedQuery(queryKey, "getItem") || isTaggedQuery(queryKey, "matchLibraryFilter"),
  });
}

export async function invalidateTags(tags: readonly ApiTag[], throwOnError = false): Promise<void> {
  return queryClient.invalidateQueries(
    {
      predicate: ({ queryKey }) => {
        const first = queryKey[0];
        if (!first || typeof first !== "object" || !("tags" in first)) return false;
        const queryTags = first.tags;
        return Array.isArray(queryTags) && tags.some((tag) => queryTags.includes(tag));
      },
    },
    { throwOnError },
  );
}

export async function invalidateReconnectData(): Promise<void> {
  return invalidateTags(
    ["library", "collections", "settings", "catalog", "backups", "schedules"],
    true,
  );
}
