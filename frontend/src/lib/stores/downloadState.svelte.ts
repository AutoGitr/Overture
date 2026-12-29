import { ASSET_LABELS } from "../../generated/settings";
import { SvelteMap } from "svelte/reactivity";
import type { DownloadEvent, DownloadTarget, ServerAsset } from "../../generated/rest/types.gen";

import { notify } from "./notificationState.svelte";

/** How long a failed download stays listed after its notice. */
const FAILURE_DISPLAY_MS = 5000;

/**
 * How many ended downloads are remembered, so one whose end arrives before
 * the request that queued it returns is not tracked as queued again.
 */
const ENDED_MEMORY = 50;

/** The worker pool a download runs in: artwork, or themes, of items and collections. */
export type DownloadLane = "art" | "theme";

/** A download, with the asset it fills; its title is empty until an event names it. */
export type DownloadJob = DownloadTarget & {
  job_id: string;
  percent: number;
  stage: string;
  /** The step the download is on, counted from 1, while it reports one. */
  step: number | null;
  steps: number | null;
  status: "pending" | "running" | "failed";
  /**
   * The row a running download holds among its lane's, kept until it ends
   * and then handed to the next one, so finishing a download never moves
   * the others; `-1` while it is not running.
   */
  slot: number;
  /** The image this client chose, as its grid showed it, until the file replaces it. */
  preview_url: string | null;
};

/** What a download's target names: its title or collection, and what it fetches. */
function buildJob(data: DownloadEvent, status?: DownloadJob["status"]): DownloadJob {
  return {
    ...data.target,
    job_id: data.id,
    percent: data.percent ?? 0,
    stage: data.stage ?? "starting",
    step: data.step,
    steps: data.steps,
    status: status ?? (data.status === "pending" ? "pending" : "running"),
    slot: -1,
    preview_url: null,
  };
}

/** What a download is doing, with its step when it reports one: "Transcoding 3/4". */
export function downloadStageLabel(job: DownloadJob): string {
  // A failed download's stage is its error message.
  if (job.status === "failed") return job.stage;
  const stage = job.stage.charAt(0).toUpperCase() + job.stage.slice(1);
  return job.step === null || job.steps === null ? stage : `${stage} ${job.step}/${job.steps}`;
}

function laneOf(job: DownloadJob): DownloadLane {
  return job.asset === "theme" ? "theme" : "art";
}

function isActive(job: DownloadJob): boolean {
  return job.status !== "failed";
}

/** The item or collection a download belongs to. */
function ownerKey(job: DownloadJob): string {
  return job.media_item_id === null
    ? `collection:${job.collection_id}`
    : `item:${job.media_item_id}`;
}

class DownloadState {
  /** Running and recently failed downloads by job id. */
  private readonly jobs = new SvelteMap<string, DownloadJob>();
  /** Each owner's job ids, so a row follows only its own downloads' progress. */
  private readonly jobIdsByOwner = new SvelteMap<string, ReadonlySet<string>>();
  /** Each listed failure's removal, so a repeat failure restarts its own timer. */
  private readonly failureTimers = new Map<string, ReturnType<typeof setTimeout>>();
  /** Downloads this client asked for, whose completion it announces. */
  private readonly requested = new Set<string>();
  /** The last downloads to finish or fail, by job id, oldest first. */
  private readonly ended = new Map<string, DownloadEvent>();

  private put(job: DownloadJob) {
    this.cancelFailureTimer(job.job_id);
    const previous = this.jobs.get(job.job_id);
    job.preview_url ??= previous?.preview_url ?? null;
    if (job.status === "running") {
      job.slot = previous?.status === "running" ? previous.slot : this.freeSlot(job);
    }
    this.jobs.set(job.job_id, job);
    const key = ownerKey(job);
    const ids = this.jobIdsByOwner.get(key);
    if (!ids?.has(job.job_id)) this.jobIdsByOwner.set(key, new Set([...(ids ?? []), job.job_id]));
  }

  private remove(jobId: string) {
    this.cancelFailureTimer(jobId);
    const job = this.jobs.get(jobId);
    if (!job) return;
    this.jobs.delete(jobId);
    const key = ownerKey(job);
    const rest = this.jobsOf(key).map((other) => other.job_id);
    if (rest.length > 0) this.jobIdsByOwner.set(key, new Set(rest));
    else this.jobIdsByOwner.delete(key);
  }

  /** The lowest row no other running download of the job's lane holds. */
  private freeSlot(job: DownloadJob): number {
    const taken = new Set(this.lane(laneOf(job)).running.map((other) => other.slot));
    let slot = 0;
    while (taken.has(slot)) slot++;
    return slot;
  }

  private jobsOf(key: string): DownloadJob[] {
    const ids = this.jobIdsByOwner.get(key) ?? [];
    return [...ids].map((id) => this.jobs.get(id)).filter((job) => job !== undefined);
  }

  private cancelFailureTimer(jobId: string) {
    clearTimeout(this.failureTimers.get(jobId));
    this.failureTimers.delete(jobId);
  }

  /** Take what an event says about a download. */
  apply(data: DownloadEvent) {
    switch (data.status) {
      case "failed": {
        this.fail(data);
        break;
      }
      case "completed":
      case "cancelled": {
        this.remove(data.id);
        this.rememberEnded(data);
        if (this.requested.delete(data.id)) this.announce(data);
        break;
      }
      default: {
        this.put(buildJob(data));
      }
    }
  }

  private rememberEnded(data: DownloadEvent) {
    this.ended.delete(data.id);
    this.ended.set(data.id, data);
    for (const jobId of this.ended.keys()) {
      if (this.ended.size <= ENDED_MEMORY) break;
      this.ended.delete(jobId);
    }
  }

  /** Announce a completed download this client asked for. */
  private announce(data: DownloadEvent) {
    if (data.status !== "completed") return;
    const { target } = data;
    const asset = ASSET_LABELS[target.asset].toLowerCase();
    if (target.collection_id !== null) {
      notify.success(`Applied the ${asset} to ${target.title}.`);
      return;
    }
    const title = target.title ? ` for ${target.title}` : "";
    notify.success(
      data.unchanged
        ? `The ${asset}${title} is already on disk.`
        : `Downloaded the ${asset}${title}.`,
    );
  }

  /**
   * Track a download this client queued, unless it already ended: then a
   * completion is announced now, and a failure was announced when it came.
   */
  trackQueued(
    jobId: string,
    target: Pick<DownloadTarget, "asset"> & Partial<DownloadTarget>,
    previewUrl: string | null = null,
  ) {
    const ended = this.ended.get(jobId);
    if (ended) {
      this.ended.delete(jobId);
      this.announce(ended);
      return;
    }
    this.requested.add(jobId);
    this.put({
      media_item_id: null,
      season_id: null,
      collection_id: null,
      title: "",
      source: "",
      ...target,
      job_id: jobId,
      percent: 0,
      stage: "queued",
      step: null,
      steps: null,
      status: "running",
      slot: -1,
      preview_url: previewUrl,
    });
  }

  private fail(data: DownloadEvent) {
    const jobId = data.id;
    this.rememberEnded(data);
    this.requested.delete(jobId);
    const failed = buildJob(data, "failed");
    failed.stage = data.error ?? "failed";
    this.put(failed);
    this.failureTimers.set(
      jobId,
      setTimeout(() => this.remove(jobId), FAILURE_DISPLAY_MS),
    );
    const asset = ASSET_LABELS[failed.asset].toLowerCase();
    notify.error(failed.stage, {
      title: failed.title
        ? `Couldn't download the ${asset} for ${failed.title}`
        : `Couldn't download the ${asset}`,
    });
  }

  /** List the snapshot's queued and running downloads, and no others. */
  replaceSnapshot(events: DownloadEvent[]) {
    const listed = new Set(events.map(({ id }) => id));
    for (const jobId of this.jobs.keys()) if (!listed.has(jobId)) this.remove(jobId);
    for (const event of events) this.put(buildJob(event));
    // A download that ended while this client was away is not announced.
    for (const jobId of this.requested) if (!this.jobs.has(jobId)) this.requested.delete(jobId);
  }

  getJobsForItem(mediaItemId: number): DownloadJob[] {
    return this.jobsOf(`item:${mediaItemId}`);
  }

  /** Whether the item has a download under way for an asset, or for any of its art. */
  isDownloading(mediaItemId: number, asset: ServerAsset | "art"): boolean {
    return this.getJobsForItem(mediaItemId).some(
      (job) => isActive(job) && (job.asset === asset || laneOf(job) === asset),
    );
  }

  /** The image chosen for the item's artwork, while the server fetches the file. */
  previewFor(mediaItemId: number, asset: ServerAsset): string | null {
    const chosen = this.getJobsForItem(mediaItemId).findLast(
      (job) => job.asset === asset && isActive(job) && job.preview_url,
    );
    return chosen?.preview_url ?? null;
  }

  /** The lane's running downloads by row, and how many wait behind them. */
  lane(lane: DownloadLane): { running: DownloadJob[]; waiting: number } {
    const running: DownloadJob[] = [];
    let waiting = 0;
    for (const job of this.jobs.values()) {
      if (laneOf(job) !== lane) continue;
      if (job.status === "running") running.push(job);
      else if (job.status === "pending") waiting++;
    }
    return { running: running.toSorted((a, b) => a.slot - b.slot), waiting };
  }

  /** The collection's download, a running or pending one before a failed one. */
  getCollectionJob(collectionId: number): DownloadJob | null {
    const jobs = this.jobsOf(`collection:${collectionId}`);
    return jobs.find(isActive) ?? jobs[0] ?? null;
  }

  isDownloadingCollection(collectionId: number): boolean {
    return this.jobsOf(`collection:${collectionId}`).some(isActive);
  }

  get activeCount(): number {
    return [...this.jobs.values()].filter(isActive).length;
  }
}

export const downloadState = new DownloadState();
