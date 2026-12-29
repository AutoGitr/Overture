import {
  hashKey,
  QueryClient,
  type DataTag,
  type Query,
  type QueryKey,
} from "@tanstack/svelte-query";
import { listItemsOptions } from "../../generated/rest/@tanstack/svelte-query.gen";
import type * as sdk from "../../generated/rest/sdk.gen";
import { hasKey, isRecord, isString } from "../utils/guards";
import { isApiError } from "./transport";

const STATUS_STALE_TIME = 5000;
const ENTITY_STALE_TIME = 15_000;
const LIST_STALE_TIME = 60_000;
const EXPENSIVE_STALE_TIME = 5 * 60_000;
/**
 * Realtime events patch these in place and every connection refetches them,
 * so refetching on a timer would only redraw the whole library.
 */
const REALTIME_STALE_TIME = Infinity;
/**
 * Library events and collection changes invalidate these by tag, so they hold
 * until what they read changes.
 */
const INVALIDATED_STALE_TIME = Infinity;

/**
 * How long each operation's data stays fresh.
 *
 * Generated query options carry no cache policy, so it is declared once here
 * and applied by operation id. Anything absent uses `ENTITY_STALE_TIME`.
 */
const STALE_TIME_BY_OPERATION = {
  getArtSources: EXPENSIVE_STALE_TIME,
  getCollectionArtSources: EXPENSIVE_STALE_TIME,
  listArtSets: EXPENSIVE_STALE_TIME,
  listCollectionArtSets: EXPENSIVE_STALE_TIME,
  // What the server offers changes only with Overture's configuration.
  getCollectionCapabilities: EXPENSIVE_STALE_TIME,
  // Where the server's web app opens titles changes only with the server.
  getServerWebLinks: EXPENSIVE_STALE_TIME,
  listCollectionFieldValues: LIST_STALE_TIME,
  // Both read the presets OvertureDB publishes, which it rebuilds daily at most.
  listCollectionPresets: EXPENSIVE_STALE_TIME,
  listPresetUses: EXPENSIVE_STALE_TIME,
  getCatalogStatus: STATUS_STALE_TIME,
  listBackups: LIST_STALE_TIME,
  listCollections: REALTIME_STALE_TIME,
  listCatalogEntries: LIST_STALE_TIME,
  getCatalogEntry: LIST_STALE_TIME,
  listItems: REALTIME_STALE_TIME,
  listSchedules: LIST_STALE_TIME,
  matchLibraryFilter: INVALIDATED_STALE_TIME,
  searchYoutube: EXPENSIVE_STALE_TIME,
} satisfies Partial<Record<keyof typeof sdk, number>>;

/** Read the operation id out of a generated tagged query key. */
export function queryOperationId(queryKey: unknown): string | null {
  const first: unknown = Array.isArray(queryKey) && queryKey[0];
  return isRecord(first) && isString(first._id) ? first._id : null;
}

function staleTimeFor(query: Query): number {
  const id = queryOperationId(query.queryKey);
  return id && hasKey(STALE_TIME_BY_OPERATION, id)
    ? STALE_TIME_BY_OPERATION[id]
    : ENTITY_STALE_TIME;
}

export const queryClient = new QueryClient({
  defaultOptions: {
    mutations: {
      retry: false,
      networkMode: "always",
    },
    queries: {
      refetchOnReconnect: true,
      refetchOnWindowFocus: false,
      networkMode: "always",
      retry: (failures, error) => failures < 2 && isApiError(error) && error.retryable,
      staleTime: staleTimeFor,
      // By default a result reports a change only to properties read so far,
      // so data that settles while a view reads only part of it (its error,
      // say, until another state shows the data) would stay stale. Svelte's
      // signals already update only what reads a changed value.
      notifyOnChangeProps: "all",
    },
  },
});

// Realtime events patch the library lists in place and keep every unchanged
// item, so comparing ten thousand items on each patch only costs time.
queryClient.setQueryDefaults(listItemsOptions().queryKey, { structuralSharing: false });

/**
 * Follow what the cache holds for *queryKey*: *onData* receives the current
 * value and every later one, from a fetch or a realtime write alike. Stores that mirror server data read it here,
 * so the cache stays the one place it is written.
 */
export function followQuery<T>(
  queryKey: DataTag<QueryKey, T, unknown>,
  onData: (data: T) => void,
): () => void {
  const hash = hashKey(queryKey);
  const report = () => {
    const data = queryClient.getQueryData(queryKey);
    if (data !== undefined) onData(data);
  };
  report();
  return queryClient.getQueryCache().subscribe((event) => {
    if (event.query.queryHash !== hash) return;
    // A query restored from the saved cache arrives with its data.
    const written = event.type === "updated" && event.action.type === "success";
    if (written || event.type === "added") report();
  });
}
