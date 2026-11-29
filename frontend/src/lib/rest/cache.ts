import {
  getItemOptions,
  getCollectionOptions,
  getCatalogCollectionIssueQueryKey,
  getCatalogEntryOptions,
  getCatalogItemIssueQueryKey,
  getSeasonsOptions,
  listBulkAssetsSchedulesQueryKey,
  listSyncSchedulesQueryKey,
} from "../../generated/rest/@tanstack/svelte-query.gen";
import type {
  ArtAssetSummary,
  AssetRead,
  BulkItemOperation,
  CatalogEntryDetail,
  CatalogMediaType,
  CatalogEntryRow,
  CollectionDetail,
  CollectionRead,
  CollectionRuleRead,
  MediaItemListResponse,
  MediaItemRead,
  MediaItemSummary,
} from "../../generated/rest/types.gen";
import type { ApiTag, SchedulesChangedEvent } from "../../generated/ws";
import { queryClient, queryOperationId } from "./queryClient";

export type CatalogTarget = { media_type: CatalogMediaType; entry_key: string };

/** What outside the query cache follows the library's items. */
export type LibraryObserver = {
  itemUpdated(item: MediaItemRead): void;
  /** Items are gone; *isGone* says which. */
  itemsRemoved(isGone: (itemId: number) => boolean): void;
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
    };
  },
];

function isTaggedQuery(queryKey: readonly unknown[], id: string): queryKey is TaggedQueryKey {
  return queryOperationId(queryKey) === id;
}

function patchLibraryQueries(
  update: (response: MediaItemListResponse, queryKey: TaggedQueryKey) => MediaItemListResponse,
): void {
  for (const [queryKey, response] of queryClient.getQueriesData<MediaItemListResponse>({
    predicate: ({ queryKey }) => isTaggedQuery(queryKey, "listItems"),
  })) {
    if (response && isTaggedQuery(queryKey, "listItems")) {
      queryClient.setQueryData(queryKey, update(response, queryKey));
    }
  }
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

function toArtSummary(asset: MediaItemRead["assets"]["poster"]): ArtAssetSummary {
  return {
    status: asset.status,
    source: asset.source,
    width: asset.width,
    height: asset.height,
    file_hash: asset.file?.hash ?? null,
    url: asset.url,
    preview_url: asset.preview_url,
  };
}

export function toLibrarySummary(item: MediaItemRead): MediaItemSummary {
  const { poster, background, theme } = item.assets;
  return {
    id: item.id,
    media_type: item.media_type,
    title: item.title,
    sort_title: item.sort_title,
    year: item.year,
    tmdb_id: item.tmdb_id,
    tvdb_id: item.tvdb_id,
    imdb_id: item.imdb_id,
    has_folder: Boolean(item.folder_path),
    library_ids: [...new Set(item.copies.map((copy) => copy.library_id))],
    monitored: item.monitored,
    directors: item.directors,
    studio: item.studio,
    assets: {
      poster: toArtSummary(poster),
      background: toArtSummary(background),
      theme: {
        status: theme.status,
        youtube_id: theme.youtube_id,
        youtube_id_source: theme.youtube_id_source,
        youtube_title: theme.youtube_title,
        duration: theme.duration,
      },
    },
    art_status: item.art_status,
    season_posters_status: item.season_posters_status,
    server_poster_version: item.server_poster_version,
    server_background_version: item.server_background_version,
    season_posters_sources: item.season_posters_sources,
    season_posters_width: item.season_posters_width,
    has_incorrect_aspect_ratio: item.has_incorrect_aspect_ratio,
    catalog_complete: item.catalog_complete,
    catalog_themerrdb: item.catalog_themerrdb,
    metadata_issues: item.metadata_issues,
    catalog_selections: item.catalog_selections,
    last_synced_at: item.last_synced_at,
    last_matched_at: item.last_matched_at,
    server_added_at: item.server_added_at,
  };
}

export function upsertLibraryItem(item: MediaItemRead): void {
  if (item.server_removed_at) {
    removeLibraryItem(item.id);
    return;
  }

  const summary = toLibrarySummary(item);
  let added = false;
  patchLibraryQueries((response, queryKey) => {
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
      added = true;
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
  let removed = false;
  patchLibraryQueries((response) => {
    const items = response.items.filter((item) => item.id !== itemId);
    if (items.length === response.items.length) return response;
    removed = true;
    return { items, total: Math.max(0, response.total - 1) };
  });
  if (removed) outdateTmdbMatches();
  queryClient.removeQueries({ queryKey: getItemOptions({ path: { item_id: itemId } }).queryKey });
}

export function findCachedLibraryItem(itemId: number): MediaItemSummary | undefined {
  for (const [, response] of queryClient.getQueriesData<MediaItemListResponse>({
    predicate: ({ queryKey }) => isTaggedQuery(queryKey, "listItems"),
  })) {
    const item = response?.items.find((current) => current.id === itemId);
    if (item) return item;
  }
}

export function findCachedCollection(collectionId: number): CollectionRead | undefined {
  for (const [, collections] of queryClient.getQueriesData<CollectionRead[]>({
    predicate: ({ queryKey }) => isTaggedQuery(queryKey, "listCollections"),
  })) {
    const collection = collections?.find((current) => current.id === collectionId);
    if (collection) return collection;
  }
}

export async function refreshItem(itemId: number | string): Promise<MediaItemRead> {
  const options = getItemOptions({ path: { item_id: Number(itemId) } });
  await queryClient.invalidateQueries({ queryKey: options.queryKey, exact: true });
  const item = await queryClient.fetchQuery(options);
  upsertLibraryItem(item);
  return item;
}

/** Mark an item's seasons stale; mounted views refetch themselves. */
export function invalidateSeasons(itemId: number | string): Promise<void> {
  return queryClient.invalidateQueries({
    queryKey: getSeasonsOptions({ path: { item_id: Number(itemId) } }).queryKey,
    exact: true,
  });
}

export function patchCollection(
  collectionId: number,
  update: Partial<CollectionRead> | ((collection: CollectionRead) => Partial<CollectionRead>),
): void {
  const apply = <T extends CollectionRead>(collection: T): T => ({
    ...collection,
    ...(typeof update === "function" ? update(collection) : update),
  });
  queryClient.setQueriesData<CollectionRead[]>(
    {
      predicate: ({ queryKey }) => isTaggedQuery(queryKey, "listCollections"),
    },
    (collections) =>
      collections?.map((collection) =>
        collection.id === collectionId ? apply(collection) : collection,
      ),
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

/** Apply a rule response without overwriting newer collection metadata. */
export function patchCollectionRule(collectionId: number, rule: CollectionRuleRead): void {
  queryClient.setQueriesData<CollectionDetail>(
    { predicate: ({ queryKey }) => isTaggedQuery(queryKey, "getCollection") },
    (collection) => (collection?.id === collectionId ? { ...collection, rule } : collection),
  );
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
  const { seasons, ...entry } = detail.draft ?? detail.entry;
  queryClient.setQueriesData<CatalogEntryRow[]>(
    { predicate: ({ queryKey }) => isTaggedQuery(queryKey, "listCatalogEntries") },
    (rows) =>
      rows?.map((row) =>
        row.entry_key === detail.entry_key && row.media_type === detail.entry.media_type
          ? {
              ...row,
              ...entry,
              has_draft: detail.draft !== null,
              season_posters: seasons?.length ?? 0,
              poster_preview_url:
                row.poster_url === entry.poster_url ? row.poster_preview_url : null,
              library_item_id: detail.library_item_id,
              library_collection_id: detail.library_collection_id,
            }
          : row,
      ),
  );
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
  const ids = new Set(item_ids);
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
    isTaggedQuery(queryKey, id) && ids.has(queryKey[0].path?.item_id ?? -1);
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
  queryClient.setQueriesData<CollectionRead[]>(
    {
      predicate: ({ queryKey }) => isTaggedQuery(queryKey, "listCollections"),
    },
    (collections) =>
      collections?.map((collection) =>
        ids.has(collection.id) ? { ...collection, monitored } : collection,
      ),
  );
}

export function invalidateTags(tags: readonly ApiTag[], throwOnError = false): Promise<void> {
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

export function invalidateReconnectData(): Promise<void> {
  return invalidateTags(
    ["library", "collections", "settings", "catalog", "sync", "backups", "bulk"],
    true,
  );
}

const SCHEDULE_LISTS = {
  sync: listSyncSchedulesQueryKey(),
  assets: listBulkAssetsSchedulesQueryKey(),
} satisfies Record<SchedulesChangedEvent["kind"], readonly unknown[]>;

/** Reload one kind's saved schedules, which the server said changed. */
export function invalidateSchedules(kind: SchedulesChangedEvent["kind"]): Promise<void> {
  return queryClient.invalidateQueries({ queryKey: SCHEDULE_LISTS[kind] });
}
