import {
  getItemOptions,
  getCollectionOptions,
  getCatalogCollectionIssueQueryKey,
  getCatalogEntryOptions,
  getCatalogItemIssueQueryKey,
  getSeasonsOptions,
  listAssetsSchedulesQueryKey,
  listSyncSchedulesQueryKey,
} from "../../generated/rest/@tanstack/svelte-query.gen";
import type {
  AssetRead,
  BulkItemOperation,
  CatalogEntryDetail,
  CatalogMediaType,
  CatalogEntryRow,
  CollectionDetail,
  CollectionPosterStyle,
  CollectionRead,
  MediaItemListResponse,
  MediaItemRead,
  MediaItemSummary,
} from "../../generated/rest/types.gen";
import type { ApiTag, SchedulesChangedEvent } from "../../generated/ws";
import { collectionPosterField } from "../utils/collections/collectionPosters";
import { toLibrarySummary } from "./mediaItemSummary";
import { queryClient, queryOperationId } from "./queryClient";

export type CatalogTarget = { media_type: CatalogMediaType; entry_key: string };

/** What outside the query cache follows the library's items. */
export type LibraryObserver = {
  itemUpdated: (item: MediaItemRead) => void;
  /** Items are gone; *isGone* says which. */
  itemsRemoved: (isGone: (itemId: number) => boolean) => void;
};

let observer: LibraryObserver | null = null;

/** Register what follows the library, so this layer stays below stores and routes. */
export function observeLibrary(next: LibraryObserver): void {
  observer = next;
}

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
    changes.added ||= patched.total > response.total;
    changes.removed ||= patched.total < response.total;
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
    removeLibraryItem(item.id);
    return;
  }

  const summary = toLibrarySummary(item);
  const { added } = patchLibraryQueries((response, queryKey) => {
    const existing = response.items.some((current) => current.id === item.id);
    const listType = queryKey[0].query?.media_type;
    const belongs = !listType || listType === item.media_type;
    if (existing) {
      if (!belongs) {
        return {
          items: response.items.filter((current) => current.id !== item.id),
          total: Math.max(0, response.total - 1),
        };
      }
      return {
        ...response,
        items: response.items.map((current) => (current.id === item.id ? summary : current)),
      };
    }
    if (belongs) {
      return {
        items: [...response.items, summary],
        total: response.total + 1,
      };
    }
    return response;
  });

  // The open item follows this query, so its detail view updates from here too.
  queryClient.setQueryData(getItemOptions({ path: { item_id: item.id } }).queryKey, item);
  // The issue contributing the item carries its selections.
  void queryClient.invalidateQueries({
    queryKey: getCatalogItemIssueQueryKey({ path: { item_id: item.id } }),
    exact: true,
  });
  observer?.itemUpdated(item);
  if (added) outdateTmdbMatches();
}

export function removeLibraryItem(itemId: number): void {
  observer?.itemsRemoved((id) => id === itemId);
  const { removed } = patchLibraryQueries((response) => {
    const items = response.items.filter((item) => item.id !== itemId);
    return items.length === response.items.length
      ? response
      : { items, total: Math.max(0, response.total - 1) };
  });
  if (removed) outdateTmdbMatches();
  queryClient.removeQueries({ queryKey: getItemOptions({ path: { item_id: itemId } }).queryKey });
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

export async function refreshItem(itemId: number | string): Promise<MediaItemRead> {
  const options = getItemOptions({ path: { item_id: Number(itemId) } });
  await queryClient.invalidateQueries({ queryKey: options.queryKey, exact: true });
  const item = await queryClient.query(options);
  upsertLibraryItem(item);
  return item;
}

/** Mark an item's seasons stale; mounted views refetch themselves. */
export async function invalidateSeasons(itemId: number | string): Promise<void> {
  return queryClient.invalidateQueries({
    queryKey: getSeasonsOptions({ path: { item_id: Number(itemId) } }).queryKey,
    exact: true,
  });
}

/** Re-read which images each Set shown has selected; Sets overlap in the slots they fill. */
export async function invalidateArtSets(): Promise<void> {
  return queryClient.invalidateQueries({
    predicate: ({ queryKey }) =>
      isTaggedQuery(queryKey, "getArtSet") || isTaggedQuery(queryKey, "getCollectionArtSet"),
  });
}

/** Replace each collection of the loaded lists by what *update* makes of it. */
function patchListedCollections(update: (collection: CollectionRead) => CollectionRead): void {
  queryClient.setQueriesData<CollectionRead[]>(
    { predicate: ({ queryKey }) => isTaggedQuery(queryKey, "listCollections") },
    (collections) => collections?.map(update),
  );
}

export function patchCollection(
  collectionId: number,
  update: Partial<CollectionRead> | ((collection: CollectionRead) => Partial<CollectionRead>),
): void {
  const apply = <T extends CollectionRead>(collection: T): T => ({
    ...collection,
    ...(typeof update === "function" ? update(collection) : update),
  });
  patchListedCollections((collection) =>
    collection.id === collectionId ? apply(collection) : collection,
  );
  queryClient.setQueriesData<CollectionDetail>(
    { predicate: ({ queryKey }) => isTaggedQuery(queryKey, "getCollection") },
    (collection) => (collection?.id === collectionId ? apply(collection) : collection),
  );
  // The issue contributing the collection carries its art and theme.
  void queryClient.invalidateQueries({
    queryKey: getCatalogCollectionIssueQueryKey({ path: { collection_id: collectionId } }),
    exact: true,
  });
}

/** Apply a collection's theme as a response returned it. */
export function patchCollectionTheme(collectionId: number, theme: AssetRead): void {
  patchCollection(collectionId, (collection) => ({
    assets: { ...collection.assets, theme },
  }));
}

export function storeCollectionDetail(collection: CollectionDetail): void {
  patchCollection(collection.id, collection);
  queryClient.setQueryData(
    getCollectionOptions({ path: { collection_id: collection.id } }).queryKey,
    collection,
  );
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
  const shown = detail.draft ?? detail.entry;
  const {
    seasons,
    poster_url_individual: _individual,
    poster_url_matte: _matte,
    poster_url_overlay: _overlay,
    ...entry
  } = shown;
  for (const [queryKey, rows] of cachedResponses<CatalogEntryRow[]>("listCatalogEntries")) {
    if (!(rows && isTaggedQuery(queryKey, "listCatalogEntries"))) continue;
    // A collection's row shows its poster of the style its list asked for.
    const posterUrl =
      shown.media_type === "collection"
        ? shown[collectionPosterField(queryKey[0].query?.posters ?? "individual")]
        : shown.poster_url;
    queryClient.setQueryData(
      queryKey,
      rows.map((row) =>
        row.entry_key === detail.entry_key && row.media_type === detail.entry.media_type
          ? {
              ...row,
              ...entry,
              poster_url: posterUrl,
              has_draft: detail.draft !== null,
              season_posters: seasons?.length ?? 0,
              poster_preview_url: row.poster_url === posterUrl ? row.poster_preview_url : null,
              library_item_id: detail.library_item_id,
              library_collection_id: detail.library_collection_id,
            }
          : row,
      ),
    );
  }
  void queryClient.invalidateQueries({
    predicate: ({ queryKey }) =>
      isTaggedQuery(queryKey, "listCatalogEntries") ||
      isTaggedQuery(queryKey, "getCatalogCounts") ||
      (isTaggedQuery(queryKey, "getTmdbCollection") &&
        queryKey[0].query?.artwork_source === "overturedb"),
  });
}

/** Apply a whole committed batch without per-item requests or list scans. */
export function applyBulkItemOperation({ item_ids, operation }: BulkItemOperation): void {
  if (operation === "artwork" || operation === "themes") {
    // Clearing selections changes completeness, which only the backend computes.
    void invalidateTags(["library"]);
    return;
  }
  const ids = new Set<number | undefined>(item_ids);
  patchLibraryQueries((response) => {
    if (operation === "delete") {
      const items = response.items.filter((item) => !ids.has(item.id));
      return { items, total: Math.max(0, response.total - (response.items.length - items.length)) };
    }
    return {
      ...response,
      items: response.items.map((item) =>
        ids.has(item.id) ? { ...item, monitored: operation === "monitor" } : item,
      ),
    };
  });

  const targets = (queryKey: readonly unknown[], id: string) =>
    isTaggedQuery(queryKey, id) && ids.has(queryKey[0].path?.item_id);
  if (operation === "delete") {
    observer?.itemsRemoved((openId) => ids.has(openId));
    outdateTmdbMatches();
    queryClient.removeQueries({
      predicate: ({ queryKey }) => targets(queryKey, "getItem") || targets(queryKey, "getSeasons"),
    });
  } else {
    queryClient.setQueriesData<MediaItemRead>(
      { predicate: ({ queryKey }) => targets(queryKey, "getItem") },
      (item) => (item ? { ...item, monitored: operation === "monitor" } : item),
    );
  }
}

export function bulkSetCollectionMonitoredInCache(
  collectionIds: number[],
  monitored: boolean,
): void {
  const ids = new Set(collectionIds);
  patchListedCollections((collection) =>
    ids.has(collection.id) ? { ...collection, monitored } : collection,
  );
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
    ["library", "collections", "settings", "catalog", "sync", "backups", "assets"],
    true,
  );
}

const SCHEDULE_LISTS = {
  sync: listSyncSchedulesQueryKey(),
  assets: listAssetsSchedulesQueryKey(),
} satisfies Record<SchedulesChangedEvent["kind"], readonly unknown[]>;

/** Reload one kind's saved schedules, which the server said changed. */
export async function invalidateSchedules(kind: SchedulesChangedEvent["kind"]): Promise<void> {
  return queryClient.invalidateQueries({ queryKey: SCHEDULE_LISTS[kind] });
}
