import { flushSync } from "svelte";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { DownloadEvent, DownloadStatus } from "../../../generated/rest/types.gen";
import { itemDownload } from "../../helpers/fixtures";
import { downloadStageLabel, downloadState } from "../../../lib/stores/downloadState.svelte";
import { libraryGate } from "../../../lib/stores/libraryGate.svelte";
import { OPERATIONS } from "../../../lib/stores/operations";
import { assetsArtState, assetsThemesState } from "../../../lib/stores/assetsJobState.svelte";

const { notify } = vi.hoisted(() => ({ notify: { error: vi.fn(), success: vi.fn() } }));
vi.mock("../../../lib/stores/notificationState.svelte", () => ({ notify }));

function itemEvent(
  id: string,
  mediaItemId: number,
  status: DownloadStatus,
  { title = "Alien", asset = "poster", ...overrides }: ItemEventOptions = {},
): DownloadEvent {
  const event = itemDownload(id, mediaItemId, status, overrides);
  return { ...event, target: { ...event.target, asset, title } };
}

/** An event of the theme download of a collection called Star Wars. */
function collectionEvent(id: string, status: DownloadStatus): DownloadEvent {
  return itemDownload(id, 1, status, {
    target: {
      asset: "theme",
      media_item_id: null,
      season_id: null,
      collection_id: 1,
      title: "Star Wars",
      source: "YouTube",
    },
  });
}

type ItemEventOptions = Partial<DownloadEvent> & {
  title?: string;
  asset?: "poster" | "theme";
};

/** Track a poster download this client queued for item 10. */
function track(jobId: string): void {
  downloadState.trackQueued(jobId, { asset: "poster", media_item_id: 10 });
}

function trackCollection(jobId: string): void {
  downloadState.trackQueued(jobId, { asset: "theme", collection_id: 1, title: "Star Wars" });
}

describe("downloadState", () => {
  beforeEach(() => downloadState.replaceSnapshot([]));

  it("tracks a running job's progress and drops it once finished", () => {
    downloadState.replaceSnapshot([itemEvent("job-1", 10, "started")]);
    downloadState.apply({
      ...itemEvent("job-1", 10, "progress", { percent: 70 }),
      stage: "writing",
    });

    expect(downloadState.activeCount).toBe(1);
    expect(downloadState.isDownloading(10, "poster")).toBe(true);
    expect(downloadState.getJobsForItem(10)[0]).toMatchObject({
      title: "Alien",
      percent: 70,
      stage: "writing",
    });

    downloadState.apply(itemEvent("job-1", 10, "completed"));

    expect(downloadState.activeCount).toBe(0);
  });

  it("announces a collection theme once its download completes", () => {
    for (const jobId of ["cancelled", "completed"]) {
      trackCollection(jobId);
    }

    downloadState.apply(collectionEvent("cancelled", "cancelled"));
    expect(notify.success).not.toHaveBeenCalled();

    downloadState.apply(collectionEvent("completed", "completed"));
    expect(notify.success).toHaveBeenCalledExactlyOnceWith("Applied the theme to Star Wars.");
    expect(downloadState.isDownloadingCollection(1)).toBe(false);
  });

  it("leaves a collection download another client queued unannounced", () => {
    downloadState.apply(collectionEvent("other", "completed"));

    expect(notify.success).not.toHaveBeenCalled();
  });

  it("announces a download that ends before its request returns, without listing it", () => {
    downloadState.apply(itemEvent("fast", 10, "completed"));
    track("fast");

    expect(downloadState.activeCount).toBe(0);
    expect(notify.success).toHaveBeenCalledExactlyOnceWith("Downloaded the poster for Alien.");
  });

  it("does not list a download that failed before its request returned", () => {
    downloadState.apply(itemEvent("broken", 10, "failed", { error: "gone" }));
    track("broken");

    expect(downloadState.activeCount).toBe(0);
    expect(notify.success).not.toHaveBeenCalled();
  });

  it("lists the running downloads of one lane", () => {
    downloadState.replaceSnapshot([
      itemEvent("job-art", 10, "started"),
      itemEvent("job-theme", 11, "started", { title: "Firefly", asset: "theme" }),
    ]);

    expect(downloadState.lane("art").running.map((job) => job.job_id)).toEqual(["job-art"]);
    expect(downloadState.lane("theme").running.map((job) => job.title)).toEqual(["Firefly"]);
  });

  it("hands a finished download's row to the next one in its lane", () => {
    downloadState.replaceSnapshot([
      itemEvent("first", 10, "started"),
      itemEvent("second", 11, "started"),
      itemEvent("theme", 12, "started", { asset: "theme" }),
    ]);
    const slots = () => downloadState.lane("art").running.map((job) => [job.job_id, job.slot]);
    expect(slots()).toEqual([
      ["first", 0],
      ["second", 1],
    ]);

    downloadState.apply(itemEvent("first", 10, "completed"));
    downloadState.apply(itemEvent("second", 11, "progress", { percent: 50 }));
    downloadState.apply(itemEvent("third", 13, "started"));

    expect(slots()).toEqual([
      ["third", 0],
      ["second", 1],
    ]);
    expect(downloadState.lane("theme").running.map((job) => job.slot)).toEqual([0]);
  });

  it("tracks pending downloads separately from the Assets workflows", () => {
    assetsArtState.reset();
    assetsThemesState.reset();
    downloadState.replaceSnapshot([
      itemEvent("art", 10, "pending"),
      collectionEvent("collection", "pending"),
    ]);

    expect(downloadState.lane("art")).toEqual({ running: [], waiting: 1 });
    expect(downloadState.lane("theme")).toEqual({ running: [], waiting: 1 });
    expect(OPERATIONS.assets.running).toBe(false);
    expect(OPERATIONS.assets.hasRun).toBe(false);
    // Downloads run beside every operation.
    expect(libraryGate.blocked("sync")).toBeNull();

    downloadState.apply(itemEvent("art", 10, "cancelled"));
    downloadState.apply(collectionEvent("collection", "cancelled"));
    expect(OPERATIONS.assets.running).toBe(false);
    expect(OPERATIONS.assets.hasRun).toBe(false);
    expect(libraryGate.blocked("sync")).toBeNull();
  });

  it("exposes an accepted queued job before realtime starts it", () => {
    track("queued-art");

    expect(downloadState.getJobsForItem(10)).toEqual([
      expect.objectContaining({ job_id: "queued-art", stage: "queued", status: "running" }),
    ]);
    expect(downloadState.activeCount).toBe(1);
  });

  it("shows a failure briefly, then removes it", () => {
    vi.useFakeTimers();
    downloadState.apply(itemEvent("job-2", 11, "failed"));

    expect(downloadState.getJobsForItem(11)[0]?.stage).toBe("failed");
    expect(notify.error).toHaveBeenLastCalledWith("failed", {
      title: "Couldn't download the poster for Alien",
    });

    vi.advanceTimersByTime(5000);

    expect(downloadState.getJobsForItem(11)).toEqual([]);
  });

  it("updates an item's downloads only when one of its own changes", () => {
    downloadState.replaceSnapshot([itemEvent("a", 1, "started"), itemEvent("b", 2, "started")]);
    let reads = 0;
    const cleanup = $effect.root(() => {
      $effect(() => {
        downloadState.getJobsForItem(1);
        reads += 1;
      });
    });
    flushSync();
    expect(reads).toBe(1);

    downloadState.apply(itemEvent("b", 2, "progress", { percent: 50 }));
    flushSync();
    expect(reads).toBe(1);

    downloadState.apply(itemEvent("a", 1, "progress", { percent: 50 }));
    flushSync();
    expect(reads).toBe(2);
    expect(downloadState.getJobsForItem(1)[0]?.percent).toBe(50);
    cleanup();
  });

  it("labels a download by its stage, with its step when it reports one", () => {
    downloadState.replaceSnapshot([
      {
        ...itemEvent("a", 1, "progress", { percent: 60 }),
        stage: "transcoding",
        step: 3,
        steps: 4,
      },
      itemEvent("b", 2, "started"),
    ]);
    const [running] = downloadState.getJobsForItem(1);
    const [starting] = downloadState.getJobsForItem(2);
    expect(running && downloadStageLabel(running)).toBe("Transcoding 3/4");
    expect(starting && downloadStageLabel(starting)).toBe("Starting");
  });

  it("lists a failure until its display time ends, unless the download starts again", () => {
    vi.useFakeTimers();
    downloadState.apply(itemEvent("a", 1, "failed"));
    expect(downloadState.getJobsForItem(1)[0]?.status).toBe("failed");
    expect(downloadState.activeCount).toBe(0);

    downloadState.apply(itemEvent("a", 1, "started"));
    vi.advanceTimersByTime(5000);
    expect(downloadState.getJobsForItem(1)[0]?.status).toBe("running");
    expect(downloadState.isDownloading(1, "poster")).toBe(true);

    downloadState.apply(itemEvent("a", 1, "completed"));
    expect(downloadState.getJobsForItem(1)).toEqual([]);
    expect(downloadState.activeCount).toBe(0);
  });

  it("prefers a collection's running download to a failed one", () => {
    vi.useFakeTimers();
    trackCollection("old");
    downloadState.apply(collectionEvent("old", "failed"));
    trackCollection("new");

    expect(downloadState.getCollectionJob(1)?.job_id).toBe("new");
    expect(downloadState.isDownloadingCollection(1)).toBe(true);
  });

  it("shows a failure's message as its stage", () => {
    downloadState.apply(itemEvent("job-1", 10, "failed", { title: "", error: "No space left" }));
    expect(downloadStageLabel(downloadState.getJobsForItem(10)[0]!)).toBe("No space left");
    expect(notify.error).toHaveBeenCalledWith("No space left", {
      title: "Couldn't download the poster",
    });
  });

  it("lists what a snapshot holds, and forgets the failures it does not", () => {
    downloadState.apply(itemEvent("running", 10, "started"));
    downloadState.apply(itemEvent("failed", 10, "failed"));
    expect(downloadState.getJobsForItem(10)).toHaveLength(2);

    downloadState.replaceSnapshot([itemEvent("running", 10, "started")]);

    expect(downloadState.getJobsForItem(10).map((job) => job.job_id)).toEqual(["running"]);
  });

  it("shows the chosen image until the download ends, also when that happens while away", () => {
    const poster = { asset: "poster", media_item_id: 10 } as const;
    downloadState.trackQueued("chosen", poster, "https://images.test/chosen.jpg");
    expect(downloadState.previewFor(10, "poster")).toBe("https://images.test/chosen.jpg");
    expect(downloadState.previewFor(10, "background")).toBeNull();

    downloadState.replaceSnapshot([itemEvent("chosen", 10, "started")]);
    expect(downloadState.previewFor(10, "poster")).toBe("https://images.test/chosen.jpg");

    downloadState.replaceSnapshot([]);
    expect(downloadState.previewFor(10, "poster")).toBeNull();

    downloadState.trackQueued("failing", poster, "https://images.test/failing.jpg");
    downloadState.apply(itemEvent("failing", 10, "failed"));
    expect(downloadState.previewFor(10, "poster")).toBeNull();
  });

  it("says when a requested file was already in place, and names no title it lacks", () => {
    notify.success.mockClear();
    track("already-there");
    downloadState.apply({
      ...itemEvent("already-there", 10, "completed", { title: "" }),
      unchanged: true,
    });
    expect(notify.success).toHaveBeenCalledExactlyOnceWith("The poster is already on disk.");
  });

  it("remembers only the latest downloads that ended before their request returned", () => {
    notify.success.mockClear();
    for (let index = 0; index <= 50; index++) {
      downloadState.apply(itemEvent(`job-${index}`, 10, "completed"));
    }
    track("job-50");
    expect(notify.success).toHaveBeenCalledOnce();
    // The oldest is forgotten, so it is listed as queued.
    track("job-0");
    expect(downloadState.getJobsForItem(10).map((job) => job.job_id)).toEqual(["job-0"]);
  });

  it("announces a requested download still under way after a snapshot, not one that is gone", () => {
    notify.success.mockClear();
    for (const jobId of ["kept", "gone"]) {
      track(jobId);
    }
    downloadState.replaceSnapshot([itemEvent("kept", 10, "pending")]);
    expect(downloadState.isDownloading(10, "art")).toBe(true);
    for (const jobId of ["gone", "kept"]) {
      downloadState.apply(itemEvent(jobId, 10, "completed"));
    }
    expect(notify.success).toHaveBeenCalledExactlyOnceWith("Downloaded the poster for Alien.");
  });
});
