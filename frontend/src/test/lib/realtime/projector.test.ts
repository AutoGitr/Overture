import { renamerState } from "../../../lib/stores/renamerState.svelte";
import type { ServerWebSocketDataMessage } from "../../../generated/ws";
import { queryClient } from "../../../lib/rest/queryClient";
import { getCatalogStatusOptions } from "../../../generated/rest/@tanstack/svelte-query.gen";
import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  projectRealtimeMessage,
  projectRealtimeSnapshot,
  resetRealtimeProjection,
} from "../../../lib/realtime/projector";
import { downloadState } from "../../../lib/stores/downloadState.svelte";
import { notify } from "../../../lib/stores/notificationState.svelte";
import { catalogSyncState, syncState } from "../../../lib/stores/jobStates.svelte";
import {
  renamerEvent,
  catalogStatus,
  catalogSyncEvent,
  itemDownload,
  jobSnapshot,
  realtimeSnapshot,
  syncEvent,
  wsMessage as event,
} from "../../helpers/fixtures";

const { invalidateSchedules } = vi.hoisted(() => ({ invalidateSchedules: vi.fn() }));
vi.mock("../../../lib/rest/cache", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../lib/rest/cache")>()),
  invalidateSchedules,
}));

const download = itemDownload("job-1", 4, "started", { percent: 10, stage: "downloading" });

describe("realtime projection", () => {
  beforeEach(() => {
    resetRealtimeProjection();
    invalidateSchedules.mockResolvedValue(undefined);
  });

  it("follows a download from its start", () => {
    projectRealtimeMessage(event("download.started", download));

    expect(downloadState.getJobsForItem(4)).toEqual([
      expect.objectContaining({ job_id: "job-1", stage: "downloading" }),
    ]);
  });

  it("forgets a job's result once the server cleared it", () => {
    syncState.apply(
      syncEvent("completed", { done: 1, total: 1, finished_at: "2026-01-01T00:00:00Z" }),
    );

    projectRealtimeMessage(
      event("job.snapshot.cleared", { kind: "sync", finished_at: "2026-01-01T00:00:00Z" }),
    );

    expect(syncState.status).toBe("idle");
  });

  it("re-reads the schedules the server announced as changed", () => {
    projectRealtimeMessage(event("schedules.changed", { kind: "assets" }));

    expect(invalidateSchedules).toHaveBeenCalledWith("assets");
  });

  it("restores a finished run from a snapshot without announcing it", () => {
    const success = vi.spyOn(notify, "success");

    projectRealtimeSnapshot(
      realtimeSnapshot({
        jobs: [jobSnapshot("sync.completed", syncEvent("completed"))],
      }),
      false,
    );

    expect(syncState.status).toBe("completed");
    expect(success).not.toHaveBeenCalled();
  });

  it("announces a run that ends live", () => {
    const success = vi.spyOn(notify, "success");

    projectRealtimeMessage(
      event(
        "sync.completed",
        syncEvent("completed", { done: 1, total: 1, finished_at: "2026-01-01T00:00:00Z" }),
      ),
    );

    expect(success).toHaveBeenCalledWith("Library sync finished.");
  });

  it("announces a run's ending once, though its findings change after it", () => {
    const success = vi.spyOn(notify, "success");
    const ending = renamerEvent("completed", {
      run_id: "run",
      finished_at: "2026-01-01T00:00:00Z",
    });

    projectRealtimeMessage(event("renamer.completed", ending));
    // A file the scan listed was deleted: the server restates the ending.
    projectRealtimeMessage(event("renamer.completed", ending, 2));

    expect(success).toHaveBeenCalledExactlyOnceWith("Renamer scan finished.");
  });

  it("resumes the jobs a continuing snapshot names and forgets the others", () => {
    syncState.apply(syncEvent("started", { total: 5 }));
    catalogSyncState.apply(catalogSyncEvent("started"));

    projectRealtimeSnapshot(
      realtimeSnapshot({
        sequence: 4,
        jobs: [jobSnapshot("sync.progress", syncEvent("progress", { done: 2, total: 5 }))],
        downloads: [download],
      }),
      true,
    );

    expect(syncState.running).toBe(true);
    expect(syncState.done).toBe(2);
    expect(catalogSyncState.status).toBe("idle");
    expect(downloadState.activeCount).toBe(1);
  });

  it("says when a run was stopped", () => {
    const info = vi.spyOn(notify, "info");

    projectRealtimeMessage(
      event("sync.stopped", syncEvent("stopped", { finished_at: "2026-01-01T00:00:00Z" })),
    );

    expect(info).toHaveBeenCalledWith("Library sync stopped.");
  });

  it("points to the log of a run that failed without saying why", () => {
    const error = vi.spyOn(notify, "error");

    projectRealtimeMessage(event("sync.failed", syncEvent("failed")));

    expect(error).toHaveBeenCalledWith("See its log in Operations.", {
      title: "Library sync failed",
    });
  });

  it("keeps every result when the server cleared a job no popup follows", () => {
    syncState.apply(syncEvent("completed", { finished_at: "2026-01-01T00:00:00Z" }));

    projectRealtimeMessage(
      event("job.snapshot.cleared", { kind: "download", finished_at: "2026-01-01T00:00:00Z" }),
    );

    expect(syncState.status).toBe("completed");
  });

  it.each([
    "collections.changed",
    "collection.updated",
    "collection.monitored",
    "library.item.upserted",
    "library.item.removed",
    "library.items.changed",
    "item.updated",
    "realtime.snapshot",
  ] as const)("leaves %s to the query cache", (name) => {
    syncState.apply(syncEvent("started", { total: 5 }));

    projectRealtimeMessage({
      epoch: "epoch",
      sequence: 1,
      event: name,
      data: {},
    } as ServerWebSocketDataMessage);

    expect(syncState.running).toBe(true);
    expect(downloadState.activeCount).toBe(0);
  });

  it("skips what a newer server's snapshot names that this client does not know", () => {
    syncState.apply(syncEvent("started", { total: 5 }));

    projectRealtimeSnapshot(
      realtimeSnapshot({
        jobs: [
          { event: "sync.paused", data: {} },
          { event: "ping", data: {} },
          jobSnapshot("renamer.progress", renamerEvent("progress")),
        ],
      }),
      true,
    );

    expect(syncState.status).toBe("idle");
    expect(renamerState.running).toBe(true);
  });
});

describe("OvertureDB sync liveness", () => {
  beforeEach(() => catalogSyncState.reset());

  it("stays released once the sync ends, whatever the status broadcast says", () => {
    projectRealtimeMessage(event("catalog.sync.started", catalogSyncEvent("started")));
    expect(catalogSyncState.running).toBe(true);

    projectRealtimeMessage(
      event(
        "catalog.sync.completed",
        catalogSyncEvent("completed", {
          finished_at: "2026-01-01T00:00:00+00:00",
        }),
        2,
      ),
    );
    expect(catalogSyncState.running).toBe(false);

    projectRealtimeMessage(
      event(
        "catalog.updated",
        catalogStatus({
          last_synced_at: "2026-01-01T00:00:00+00:00",
          last_status: "success",
        }),
        3,
      ),
    );

    expect(catalogSyncState.running).toBe(false);
    expect(queryClient.getQueryData(getCatalogStatusOptions().queryKey)?.last_status).toBe(
      "success",
    );
  });

  it("reports the failure and releases the button", () => {
    projectRealtimeMessage(event("catalog.sync.started", catalogSyncEvent("started")));
    projectRealtimeMessage(
      event(
        "catalog.sync.failed",
        catalogSyncEvent("failed", {
          job: {
            kind: "catalog_sync",
            status: "failed",
            error: { message: "catalog unreachable" },
          },
        }),
        2,
      ),
    );

    expect(catalogSyncState.running).toBe(false);
    expect(catalogSyncState.error).toBe("catalog unreachable");
  });
});
