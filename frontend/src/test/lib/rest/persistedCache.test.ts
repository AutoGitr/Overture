import { dehydrate, QueryClient } from "@tanstack/svelte-query";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  getItemOptions,
  getSettingsOptions,
  listItemsOptions,
} from "../../../generated/rest/@tanstack/svelte-query.gen";
import { forgetCache, restoreCache } from "../../../lib/rest/persistedCache";
import { queryClient } from "../../../lib/rest/queryClient";
import { appSettings, mediaItem, mediaSummary } from "../../helpers/fixtures";

const moviesKey = listItemsOptions({ query: { media_type: "movie" } }).queryKey;
const settingsKey = getSettingsOptions().queryKey;
const itemKey = getItemOptions({ path: { item_id: 1 } }).queryKey;
const movies = { items: [mediaSummary({ id: 1, title: "Alien" })], total: 1 };

/** Let the save that follows a change run, as it does once changes pause. */
async function saved(): Promise<void> {
  await vi.advanceTimersByTimeAsync(1000);
  // The write itself settles on IndexedDB's own schedule.
  await vi.waitFor(async () => {
    queryClient.clear();
    await restoreCache();
    expect(queryClient.getQueryData(settingsKey)).toBeDefined();
  });
}

/** Store *value* as the saved cache, as another build would have. */
async function writeSaved(value: unknown): Promise<void> {
  const database = await new Promise<IDBDatabase>((resolve, reject) => {
    const open = indexedDB.open("overture", 1);
    open.addEventListener("upgradeneeded", () => {
      open.result.createObjectStore("query-cache");
    });
    open.addEventListener("success", () => resolve(open.result));
    open.addEventListener("error", () => reject(new Error("IndexedDB failed")));
  });
  await new Promise((resolve, reject) => {
    const put = database.transaction("query-cache", "readwrite").objectStore("query-cache");
    const request = put.put(value, "rest");
    request.addEventListener("success", resolve);
    request.addEventListener("error", () => reject(new Error("IndexedDB failed")));
  });
  database.close();
}

describe("persistedCache", () => {
  afterEach(async () => {
    forgetCache();
    await vi.waitFor(async () => {
      queryClient.clear();
      await restoreCache();
      expect(queryClient.getQueryData(settingsKey)).toBeUndefined();
    });
    vi.useRealTimers();
    queryClient.clear();
  });

  it("restores the lists it keeps, marked for a refetch, and nothing else", async () => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    await restoreCache();
    queryClient.setQueryData(moviesKey, movies);
    queryClient.setQueryData(settingsKey, appSettings({ workflow: "themes" }));
    queryClient.setQueryData(itemKey, mediaItem({ id: 1 }));

    await saved();

    expect(queryClient.getQueryData(moviesKey)).toEqual(movies);
    expect(queryClient.getQueryData(settingsKey)).toMatchObject({ workflow: "themes" });
    expect(queryClient.getQueryData(itemKey)).toBeUndefined();
    expect(queryClient.getQueryState(moviesKey)?.isInvalidated).toBe(true);
  });

  it("ignores a copy another build saved", async () => {
    const other = new QueryClient();
    other.setQueryData(settingsKey, appSettings());
    await writeSaved({ version: "0.0.0-other", state: dehydrate(other) });

    queryClient.clear();
    await restoreCache();

    expect(queryClient.getQueryData(settingsKey)).toBeUndefined();
  });

  it("forgets the saved copy", async () => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    await restoreCache();
    queryClient.setQueryData(settingsKey, appSettings());
    await saved();

    forgetCache();

    await vi.waitFor(async () => {
      queryClient.clear();
      await restoreCache();
      expect(queryClient.getQueryData(settingsKey)).toBeUndefined();
    });
  });

  it.each([
    ["read", "get", "Could not read the saved cache"],
    ["forgotten", "delete", "Could not forget the saved cache"],
    ["written", "put", "Could not save the cache"],
  ] as const)("goes on without a copy that cannot be %s", async (_case, method, message) => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    await restoreCache();
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const failure = new DOMException("Disk full", "QuotaExceededError");
    vi.spyOn(IDBObjectStore.prototype, method).mockImplementation(() => {
      const request = Object.assign(new EventTarget(), { error: failure });
      queueMicrotask(() => void request.dispatchEvent(new Event("error")));
      return request as unknown as IDBRequest;
    });

    if (method === "get") await restoreCache();
    else if (method === "delete") forgetCache();
    else {
      queryClient.setQueryData(settingsKey, appSettings());
      await vi.advanceTimersByTimeAsync(1000);
    }

    await vi.waitFor(() => expect(warn).toHaveBeenCalledWith(message, failure));
    vi.restoreAllMocks();
  });
});
