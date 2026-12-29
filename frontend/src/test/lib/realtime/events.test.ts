import * as fc from "fast-check";
import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  listBackupsOptions,
  getCatalogStatusOptions,
  getItemOptions,
  getSeasonsOptions,
  listCatalogEntriesOptions,
  listCollectionsOptions,
  listItemsOptions,
  listSchedulesOptions,
  searchTmdbOptions,
} from "../../../generated/rest/@tanstack/svelte-query.gen";
import type { JobEvent, JobKind, WebSocketEvents } from "../../../generated/rest/types.gen";
import {
  applyLiveEvent,
  forgetLiveState,
  isServerMessage,
  showSnapshot,
} from "../../../lib/realtime/events";
import { JOB_STATES } from "../../../lib/stores/jobStates.svelte";
import { queryClient } from "../../../lib/rest/queryClient";
import { ApiError } from "../../../lib/rest/transport";
import { goToItem, navigate, route } from "../../../lib/router/routes";
import { downloadState } from "../../../lib/stores/downloadState.svelte";
import { mediaServerState } from "../../../lib/stores/mediaServerState.svelte";
import { notify } from "../../../lib/stores/notificationState.svelte";
import { realtimeConnectionState } from "../../../lib/stores/realtimeConnectionState.svelte";
import { keysOf } from "../../../lib/utils/records";
import {
  auditEvent,
  catalogStatus,
  itemDownload,
  jobEvent,
  mediaItem,
  realtimeSnapshot,
  season,
  syncEvent,
  wsMessage,
} from "../../helpers/fixtures";

const movie = mediaItem({ id: 1, title: "Alien", media_type: "movie" });
const show = mediaItem({ id: 2, title: "Twin Peaks", media_type: "show" });

/** One cached answer of each kind the events reach. */
const CACHED = {
  library: listItemsOptions({ query: { media_type: "movie" } }).queryKey,
  item: getItemOptions({ path: { item_id: movie.id } }).queryKey,
  seasons: getSeasonsOptions({ path: { item_id: show.id } }).queryKey,
  collections: listCollectionsOptions().queryKey,
  catalog: listCatalogEntriesOptions({ query: { media_type: "movie" } }).queryKey,
  schedules: listSchedulesOptions().queryKey,
  backups: listBackupsOptions().queryKey,
  tmdb: searchTmdbOptions({ query: { media_type: "movie", query: "alien" } }).queryKey,
} as const;

type Cached = keyof typeof CACHED;

/** The cached answers marked for another read. */
const stale = (): Cached[] =>
  keysOf(CACHED).filter((name) => queryClient.getQueryState(CACHED[name])?.isInvalidated);

function receive<Event extends Parameters<typeof wsMessage>[0]>(
  event: Event,
  data: WebSocketEvents[Event],
): void {
  applyLiveEvent(wsMessage(event, data));
}

beforeEach(async () => {
  for (const method of keysOf(notify)) vi.spyOn(notify, method);
  forgetLiveState();
  queryClient.clear();
  for (const key of Object.values(CACHED)) queryClient.setQueryData(key, []);
  queryClient.setQueryData(CACHED.library, { items: [] });
  queryClient.setQueryData(CACHED.item, movie);
  queryClient.setQueryData(CACHED.seasons, [season()]);
  await navigate("/movies", { replace: true });
});

describe("a run's events", () => {
  const CHANGED: Record<JobKind, Cached[]> = {
    sync: ["library", "item", "seasons", "collections", "tmdb"],
    assets_art: ["library", "item", "seasons"],
    assets_themes: ["library", "item", "seasons", "collections"],
    backup: ["backups"],
    audit: [],
    audit_fix: [],
    catalog_sync: [],
    renamer: [],
  };

  it.each(keysOf(CHANGED))("re-read what a %s run changed once it ends, and only then", (kind) => {
    receive("job", jobEvent(kind, "started", {}));
    receive("job", jobEvent(kind, "progress", { done: 1 }));
    expect(JOB_STATES[kind].done).toBe(1);
    expect(stale()).toEqual([]);

    receive("job", jobEvent(kind, "completed", {}));
    expect(JOB_STATES[kind].running).toBe(false);
    expect(stale()).toEqual(CHANGED[kind]);
  });

  it.each([
    ["completed", "success", ["Library sync finished."]],
    ["stopped", "info", ["Library sync stopped."]],
    ["failed", "error", ["Plex is gone", { title: "Library sync failed" }]],
  ] as const)("say once that a run %s", (status, method, said) => {
    const ended = syncEvent(status, { error: status === "failed" ? "Plex is gone" : null });

    receive("job", ended);
    // A finished run's last event comes again when one of its findings changes.
    receive("job", ended);

    expect(notify[method]).toHaveBeenCalledExactlyOnceWith(...said);
  });

  it("point to the log when a failed run gives no reason", () => {
    receive("job", syncEvent("failed"));

    expect(notify.error).toHaveBeenCalledWith("See its log in Operations.", {
      title: "Library sync failed",
    });
  });

  it("are left alone when a newer server runs a kind this build does not know", () => {
    const unknown = { ...syncEvent("completed"), kind: "repaint" } as unknown as JobEvent;

    receive("job", unknown);
    showSnapshot(realtimeSnapshot({ jobs: [unknown] }), true);

    expect(notify.success).not.toHaveBeenCalled();
    expect(stale()).toEqual([]);
  });

  it("end with the result another client cleared", () => {
    receive("job", auditEvent("completed", { done: 3 }));
    receive("job.snapshot.cleared", { kind: "audit" });

    expect(JOB_STATES.audit.status).toBe("idle");
  });
});

describe("a snapshot", () => {
  it("shows its jobs and downloads without announcing them", () => {
    downloadState.apply(itemDownload("gone", 1, "started"));

    showSnapshot(
      realtimeSnapshot({
        jobs: [syncEvent("completed", { done: 5 })],
        downloads: [itemDownload("running", 2, "started")],
      }),
      false,
    );

    expect(JOB_STATES.sync.done).toBe(5);
    expect(downloadState.getJobsForItem(1)).toEqual([]);
    expect(downloadState.isDownloading(2, "poster")).toBe(true);
    expect(notify.success).not.toHaveBeenCalled();
    expect(queryClient.getQueryData(getCatalogStatusOptions().queryKey)).toEqual(catalogStatus());
  });

  it("forgets a job whose result was cleared while the connection was down", () => {
    receive("job", auditEvent("completed"));
    receive("job", syncEvent("progress", { done: 1 }));

    showSnapshot(realtimeSnapshot({ jobs: [syncEvent("progress", { done: 2 })] }), true);

    expect(JOB_STATES.audit.status).toBe("idle");
    expect(JOB_STATES.sync.done).toBe(2);
  });
});

it("follows a download until it has filled its asset", () => {
  receive("download", itemDownload("a", 1, "started"));
  expect(downloadState.isDownloading(1, "poster")).toBe(true);

  receive("download", itemDownload("a", 1, "completed"));
  expect(downloadState.getJobsForItem(1)).toEqual([]);
});

describe("a changed record", () => {
  it("re-reads collections and the catalog for a collection, also while a sync runs", () => {
    receive("job", syncEvent("started"));

    receive("collection.updated", { collection_id: 1, titles: false });
    expect(stale()).toEqual(["collections", "catalog"]);

    receive("collection.updated", { collection_id: 1, titles: true });
    expect(stale()).toEqual(["item", "collections", "catalog"]);
  });

  it("re-reads collections and the titles they hold when several changed", () => {
    receive("collections.changed", null);

    expect(stale()).toEqual(["item", "collections", "catalog"]);
  });

  it("shows a stored title at once, and re-reads its seasons", () => {
    receive("library.item.upserted", { item: { ...movie, title: "Alien (1979)" } });
    receive("library.item.upserted", { item: show });

    expect(queryClient.getQueryData(CACHED.library)).toMatchObject({
      items: [{ title: "Alien (1979)" }],
    });
    expect(queryClient.getQueryData(CACHED.item)).toMatchObject({ title: "Alien (1979)" });
    expect(stale()).toContain("seasons");
  });

  it("leaves the page of a title that is removed", async () => {
    await goToItem(movie);
    expect(route.pathname).toContain("/movies/1-");

    receive("library.items.removed", { item_ids: [show.id, movie.id] });

    await vi.waitFor(() => expect(route.pathname).toBe("/movies"));
    expect(queryClient.getQueryData(CACHED.item)).toBeUndefined();
  });

  it("stays on the page of a title that another change leaves", async () => {
    await goToItem(movie);

    receive("library.items.removed", { item_ids: [show.id] });
    receive("library.items.monitored", { item_ids: [movie.id], monitored: false });

    expect(queryClient.getQueryData(CACHED.item)).toMatchObject({ monitored: false });
    expect(route.pathname).toContain("/movies/1-");
  });

  it("names a media server that stopped answering", () => {
    receive("media-server.status", {
      server_id: 1,
      title: "Plex",
      state: "unreachable",
      message: "timed out",
    });

    expect(mediaServerState.down.map((server) => server.title)).toEqual(["Plex"]);
  });

  it("re-reads the schedules when one changed", () => {
    receive("schedules.changed", null);

    expect(stale()).toEqual(["schedules"]);
  });

  it("re-reads everything a new catalog can change, and says when that fails", async () => {
    const status = catalogStatus({ enabled: false });
    vi.spyOn(queryClient, "invalidateQueries").mockRejectedValueOnce(
      new ApiError("Library unavailable", 503),
    );

    receive("catalog.updated", status);

    expect(queryClient.getQueryData(getCatalogStatusOptions().queryKey)).toEqual(status);
    await vi.waitFor(() => expect(realtimeConnectionState.error).toBe("Library unavailable"));

    receive("catalog.updated", status);
    expect(stale()).toEqual(expect.arrayContaining(["library", "collections", "catalog"]));
  });
});

describe("isServerMessage", () => {
  it("knows a ping and every whole message of a known event", () => {
    expect(isServerMessage({ event: "ping" })).toBe(true);
    expect(isServerMessage(wsMessage("collections.changed", null))).toBe(true);
    expect(
      isServerMessage({ ...wsMessage("collections.changed", null), event: "realtime.snapshot" }),
    ).toBe(true);
  });

  it("refuses an event of a newer server, and any value without what a message holds", async () => {
    const whole = { ...wsMessage("collections.changed", null) };
    expect(isServerMessage({ ...whole, event: "something.new" })).toBe(false);
    await fc.assert(
      fc.property(fc.constantFrom(...keysOf(whole)), fc.anything(), (field, junk) => {
        const { [field]: _dropped, ...partial } = whole;
        expect(isServerMessage(partial)).toBe(false);
        expect(isServerMessage(junk)).toBe(false);
      }),
    );
  });
});
