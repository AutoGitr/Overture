import { dehydrate, hydrate, type DehydratedState } from "@tanstack/svelte-query";
import { isRecord } from "../utils/guards";
import { present } from "../utils/present";
import { queryClient, queryOperationId } from "./queryClient";

/** The lists a reload draws before the server answers. */
const KEPT_OPERATIONS: ReadonlySet<string> = new Set([
  "listItems",
  "listCollections",
  "getSettings",
]);
const DATABASE = "overture";
const STORE = "query-cache";
const ENTRY = "rest";
/** Realtime patches arrive in bursts; the cache is saved once they pause. */
const SAVE_DELAY_MS = 1000;
/** Startup waits this long at most for storage, which can stall, before it goes on without it. */
const RESTORE_WAIT_MS = 1000;

/** What a build saved; another build's shapes may differ, so it is not read. */
type SavedCache = { version: string; state: DehydratedState };

function isSavedCache(value: unknown): value is SavedCache {
  return isRecord(value) && value.version === __APP_VERSION__;
}

let database: Promise<IDBDatabase> | null = null;
let saveTimer: ReturnType<typeof setTimeout> | undefined;
let following = false;

async function settled<T>(request: IDBRequest<T>): Promise<T> {
  return new Promise((resolve, reject) => {
    request.addEventListener("success", () => resolve(request.result));
    request.addEventListener("error", () => reject(present(request.error, "The request's error")));
  });
}

async function openDatabase(): Promise<IDBDatabase> {
  const request = indexedDB.open(DATABASE, 1);
  request.addEventListener("upgradeneeded", () => {
    request.result.createObjectStore(STORE);
  });
  return settled(request);
}

async function store(mode: IDBTransactionMode): Promise<IDBObjectStore> {
  database ??= openDatabase();
  return (await database).transaction(STORE, mode).objectStore(STORE);
}

function kept({ queryKey }: { queryKey: unknown }): boolean {
  return KEPT_OPERATIONS.has(queryOperationId(queryKey) ?? "");
}

async function save(): Promise<void> {
  const state = dehydrate(queryClient, {
    shouldDehydrateQuery: (query) => query.state.status === "success" && kept(query),
  });
  const saved: SavedCache = { version: __APP_VERSION__, state };
  await settled((await store("readwrite")).put(saved, ENTRY));
}

async function restore(): Promise<void> {
  try {
    const saved: unknown = await settled((await store("readonly")).get(ENTRY));
    if (!isSavedCache(saved)) return;
    hydrate(queryClient, saved.state);
    // Shown at once, but each view that reads one refetches it behind the
    // saved copy, as the realtime connection that would may never come up.
    void queryClient.invalidateQueries({
      predicate: kept,
      refetchType: "none",
    });
  } catch (error) {
    console.warn("Could not read the saved cache", error);
  }
}

function followChanges(): void {
  if (following) return;
  following = true;
  queryClient.getQueryCache().subscribe((event) => {
    if (event.type !== "updated" || event.action.type !== "success" || !kept(event.query)) {
      return;
    }
    clearTimeout(saveTimer);
    saveTimer = setTimeout(() => {
      save().catch((error: unknown) => console.warn("Could not save the cache", error));
    }, SAVE_DELAY_MS);
  });
}

/**
 * Put the lists the last session saved back in the cache, then keep saving
 * them as they change.
 */
export async function restoreCache(): Promise<void> {
  followChanges();
  await Promise.race([
    restore(),
    new Promise((resolve) => {
      setTimeout(resolve, RESTORE_WAIT_MS);
    }),
  ]);
}

/** Forget the saved cache, so the next person to sign in starts empty. */
export function forgetCache(): void {
  clearTimeout(saveTimer);
  store("readwrite")
    .then(async (entries) => settled(entries.delete(ENTRY)))
    .catch((error: unknown) => console.warn("Could not forget the saved cache", error));
}
