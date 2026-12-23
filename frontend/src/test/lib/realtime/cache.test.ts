import { beforeEach, describe, expect, it, vi } from "vitest";
import { getCatalogStatusOptions } from "../../../generated/rest/@tanstack/svelte-query.gen";
import type { DownloadJobEvent } from "../../../generated/ws";
import {
  applyRestCachePolicy,
  refreshRemovedDownloadTargets,
  reportRefreshFailure,
} from "../../../lib/realtime/cache";
import { queryClient } from "../../../lib/rest/queryClient";
import { ApiError } from "../../../lib/rest/transport";
import { realtimeConnectionState } from "../../../lib/stores/realtimeConnectionState.svelte";
import { syncState } from "../../../lib/stores/jobStates.svelte";
import {
  catalogStatus,
  itemDownload,
  mediaItem,
  syncEvent,
  wsMessage as message,
} from "../../helpers/fixtures";

const rest = vi.hoisted(() => ({
  applyBulkItemOperation: vi.fn(),
  invalidateCollectionLinks: vi.fn(),
  invalidateReconnectData: vi.fn(),
  invalidateSeasons: vi.fn(),
  invalidateTags: vi.fn(),
  patchCollection: vi.fn(),
  refreshItem: vi.fn(),
  removeLibraryItem: vi.fn(),
  upsertLibraryItem: vi.fn(),
}));
vi.mock("../../../lib/rest/cache", () => rest);

function collectionDownload(id: string): DownloadJobEvent {
  return {
    percent: null,
    stage: null,
    step: null,
    steps: null,
    unchanged: false,
    job: {
      id,
      kind: "download",
      status: "completed",
      target: {
        target_type: "collection",
        job_type: "collection_theme",
        art_type: null,
        source: null,
        collection_id: 1,
        title: "Saga",
      },
      error: null,
    },
  };
}

describe("realtime REST cache policy", () => {
  beforeEach(() => {
    vi.resetAllMocks();
    queryClient.clear();
    realtimeConnectionState.reset();
    syncState.reset();
    rest.refreshItem.mockResolvedValue(undefined);
    rest.invalidateSeasons.mockResolvedValue(undefined);
    rest.invalidateTags.mockResolvedValue(undefined);
    rest.invalidateReconnectData.mockResolvedValue(undefined);
    rest.invalidateCollectionLinks.mockResolvedValue(undefined);
  });

  it("re-reads collections, catalog links and titles' collection links, never the library lists", () => {
    applyRestCachePolicy(message("collections.changed", null));
    expect(rest.invalidateTags).toHaveBeenCalledExactlyOnceWith(["collections", "catalog"]);
    expect(rest.invalidateCollectionLinks).toHaveBeenCalledOnce();
  });

  it("refreshes individual collection changes while coalescing full sync updates", () => {
    applyRestCachePolicy(message("collection.updated", { collection_id: 1, titles: true }));
    expect(rest.invalidateTags).toHaveBeenCalledExactlyOnceWith(["collections", "catalog"]);
    expect(rest.invalidateCollectionLinks).toHaveBeenCalledOnce();
    rest.invalidateTags.mockClear();
    syncState.apply(syncEvent("started"));
    applyRestCachePolicy(message("collection.updated", { collection_id: 2, titles: true }));
    expect(rest.invalidateTags).not.toHaveBeenCalled();
    applyRestCachePolicy(message("collections.changed", null));
    expect(rest.invalidateTags).toHaveBeenCalledTimes(1);
  });

  it("re-reads titles' collection links only when the titles a collection links change", () => {
    applyRestCachePolicy(message("collection.updated", { collection_id: 1, titles: false }));
    expect(rest.invalidateTags).toHaveBeenCalledExactlyOnceWith(["collections", "catalog"]);
    expect(rest.invalidateCollectionLinks).not.toHaveBeenCalled();
  });

  it("stores an item a user action changed, but leaves sync's items to the sync refresh", () => {
    const item = mediaItem({ id: 4 });

    applyRestCachePolicy(message("library.item.upserted", { item, source: "sync" }));
    expect(rest.upsertLibraryItem).not.toHaveBeenCalled();

    applyRestCachePolicy(message("library.item.upserted", { item, source: "art.match" }));
    expect(rest.upsertLibraryItem).toHaveBeenCalledWith(item);
    expect(rest.invalidateSeasons).toHaveBeenCalledWith(4);
  });

  it("applies bulk changes and removals to the library", () => {
    applyRestCachePolicy(
      message("library.items.changed", { item_ids: [1, 2], operation: "monitor", errors: {} }),
    );
    applyRestCachePolicy(
      message("library.item.removed", {
        media_item_id: 3,
        media_type: "movie",
        source: "library.deleted",
      }),
    );

    expect(rest.applyBulkItemOperation).toHaveBeenCalledWith({
      item_ids: [1, 2],
      operation: "monitor",
      errors: {},
    });
    expect(rest.removeLibraryItem).toHaveBeenCalledWith(3);
  });

  it("stores a new catalog status and re-reads what depends on it", () => {
    const status = catalogStatus({ enabled: false });

    applyRestCachePolicy(message("catalog.updated", status));

    expect(queryClient.getQueryData(getCatalogStatusOptions().queryKey)).toEqual(status);
    expect(rest.invalidateReconnectData).toHaveBeenCalledOnce();
  });

  it("re-reads an updated item and then its seasons", async () => {
    applyRestCachePolicy(message("item.updated", { media_item_id: 9 }));

    await vi.waitFor(() => expect(rest.invalidateSeasons).toHaveBeenCalledWith(9));
    expect(rest.refreshItem).toHaveBeenCalledWith(9);
  });

  it.each(["download.completed", "download.failed", "download.cancelled"] as const)(
    "leaves entity data to domain events after %s",
    (event) => {
      applyRestCachePolicy(message(event, itemDownload("a", 5, "completed")));
      applyRestCachePolicy(message(event, collectionDownload("b")));

      expect(rest.invalidateSeasons).not.toHaveBeenCalled();
      expect(rest.refreshItem).not.toHaveBeenCalled();
      expect(rest.invalidateTags).not.toHaveBeenCalled();
    },
  );

  it.each([
    ["backup.completed", ["backups"]],
    ["backup.failed", ["backups"]],
    ["sync.completed", ["library", "collections", "sync", "tmdb"]],
    ["sync.stopped", ["library", "collections", "sync", "tmdb"]],
    ["sync.failed", ["library", "collections", "sync", "tmdb"]],
    ["assets.art.completed", ["library"]],
    ["assets.art.stopped", ["library"]],
    ["assets.art.failed", ["library"]],
    ["assets.themes.completed", ["library", "collections"]],
    ["assets.themes.stopped", ["library", "collections"]],
    ["assets.themes.failed", ["library", "collections"]],
  ] as const)("marks the data a %s event changes stale", (event, tags) => {
    applyRestCachePolicy(message(event, syncEvent("completed")));

    expect(rest.invalidateTags).toHaveBeenCalledExactlyOnceWith(tags);
  });

  it("leaves the caches alone for progress events", () => {
    applyRestCachePolicy(message("sync.progress", syncEvent("progress", { done: 1 })));

    expect(Object.values(rest).every((fn) => fn.mock.calls.length === 0)).toBe(true);
  });

  it("refreshes the targets of downloads that ended while the client was away", async () => {
    const stillRunning = itemDownload("running", 1, "completed");

    refreshRemovedDownloadTargets(
      [
        stillRunning,
        itemDownload("ended", 2, "completed"),
        itemDownload("second-slot", 2, "completed"),
        collectionDownload("theme"),
        collectionDownload("other-theme"),
      ],
      [stillRunning],
    );

    await vi.waitFor(() => expect(rest.refreshItem).toHaveBeenCalledWith(2));
    expect(rest.refreshItem).toHaveBeenCalledTimes(1);
    expect(rest.invalidateTags).toHaveBeenCalledExactlyOnceWith(["collections"]);
  });
});

describe("live refresh failures", () => {
  beforeEach(() => realtimeConnectionState.reset());

  it("surface on the live connection", () => {
    reportRefreshFailure(new ApiError("Item unavailable", 503));

    expect(realtimeConnectionState.error).toBe("Item unavailable");
  });

  it("ignore a refresh that was cancelled", () => {
    class AbortError extends Error {
      override name = "AbortError";
    }
    reportRefreshFailure(new AbortError("Aborted"));

    expect(realtimeConnectionState.error).toBe("");
  });

  it("reach the live connection when an item refresh fails", async () => {
    vi.resetAllMocks();
    rest.refreshItem.mockRejectedValue(new ApiError("Item unavailable", 503));

    applyRestCachePolicy(message("item.updated", { media_item_id: 9 }));

    await vi.waitFor(() => expect(realtimeConnectionState.error).toBe("Item unavailable"));
    expect(rest.invalidateSeasons).not.toHaveBeenCalled();
  });
});
