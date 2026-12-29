import { clearJobSnapshot } from "../../generated/rest/sdk.gen";
import type { JobEvent, JobOutcome, LifecycleStatus } from "../../generated/rest/types.gen";
import { serverClock } from "./serverClock";
import { JobLogFeed } from "./jobLogFeed.svelte";

export type JobStatus = "idle" | "running" | Exclude<LifecycleStatus, "started" | "progress">;

/**
 * One background job as its realtime events describe it.
 *
 * Every job publishes the same envelope, and each event says all of it, so
 * the state is what the latest one said; a job whose events say more extends
 * this class. What the run did is counted from its log alone (`count`), so
 * the figures always match the log's filters.
 */
export class JobLifecycleState {
  status = $state<JobStatus>("idle");
  /** The run shown; empty until one of its events names it. */
  run_id = $state("");
  done = $state(0);
  /** Every target the run will report on; `null` until the run has planned them. */
  total = $state<number | null>(null);
  /** What the run has read while planning, which shows it working until the total is known. */
  read = $state(0);
  readonly log = new JobLogFeed();
  started_at = $state<string | null>(null);
  finished_at = $state<string | null>(null);
  /** The saved schedule that started the run; `null` when started by hand. */
  schedule = $state<string | null>(null);
  error = $state<string | null>(null);
  /** A stop was accepted and the run has not ended yet. */
  stopping = $state(false);

  /** The targets the run's log reported with `outcome`. */
  count(outcome: JobOutcome): number {
    return this.log.targets[outcome] ?? 0;
  }

  get running(): boolean {
    return this.status === "running";
  }

  /**
   * Whether there is a run to show: one in progress, or what the last one
   * left behind. A job popup shows its results exactly while this holds, so
   * the view follows the job instead of guessing ahead of the server.
   */
  get hasRun(): boolean {
    return this.status !== "idle";
  }

  /** Percentage done, unrounded so a long run's bar moves with every item. */
  get progress(): number {
    return this.total ? (this.done / this.total) * 100 : 0;
  }

  /** Whether the run is still building its work list, so its total is unknown. */
  get planning(): boolean {
    return this.running && this.total === null;
  }

  /** Take what an event says about the run. */
  apply(event: JobEvent) {
    const { status } = event;
    this.status = status === "started" || status === "progress" ? "running" : status;
    this.run_id = event.run_id;
    this.error = event.error;
    this.done = event.done;
    this.total = event.total;
    this.read = event.read;
    this.started_at = event.started_at;
    this.finished_at = event.finished_at;
    this.schedule = event.schedule;
    this.stopping &&= this.running;
    this.log.apply(event);
  }

  /**
   * Show an accepted start request as running while its first realtime event
   * is on the way. A run's own events may arrive before the request's answer,
   * so only a job that has not reported anything yet is changed.
   */
  markStartAccepted() {
    if (this.status !== "idle") return;
    this.status = "running";
    this.started_at = serverClock.isoNow();
  }

  /** Keep "Stopping" on screen from the accepted stop until the run ends. */
  markStopRequested() {
    if (this.running) this.stopping = true;
  }

  /** Clear a finished run here and on the server, which refuses once another run replaced it. */
  async clear() {
    await clearJobSnapshot({ path: { run_id: this.run_id } });
    this.reset();
  }

  /** Forget everything the job showed, as after a cleared result. */
  reset() {
    this.status = "idle";
    this.run_id = "";
    this.done = 0;
    this.total = null;
    this.read = 0;
    this.log.reset();
    this.started_at = null;
    this.finished_at = null;
    this.schedule = null;
    this.error = null;
    this.stopping = false;
  }
}
