import { SvelteMap, SvelteSet } from "svelte/reactivity";
import { getJobLog } from "../../generated/rest/sdk.gen";
import type { JobEnvelope, JobLogEntry, JobOutcome } from "../../generated/ws";
import { settingsState } from "./settingsState.svelte";
import { errorMessage } from "../utils/errors";
import { OUTCOMES, OUTCOME_TONES } from "../utils/operations/jobLog";
import { orderGroups, type ResultGroup } from "../utils/operations/resultGroups";

/** Lines fetched per request. */
const PAGE_SIZE = 200;
/** Lines kept on each side of the visible ones; farther ones are fetched again when needed. */
const KEEP = 1000;

/** The log fields every job event carries. */
type JobLogEvent = Pick<
  JobEnvelope,
  "run_id" | "log_total" | "log_outcomes" | "log_targets" | "log_servers" | "log"
>;

/**
 * One run's progress log.
 *
 * The whole log is stored with the run, so a view lists `total` lines and
 * holds only those near what it shows: live lines arrive numbered with the
 * run's events, and the rest are paged in as they scroll into view. A job
 * that is not persisted numbers its live lines itself.
 *
 * Hiding outcomes, or the lines about a media server, lists only the other
 * lines: `total` and the positions in `lines` then count among those, and the
 * server pages them filtered. A line about no server is never hidden by a
 * server filter.
 */
export class JobLogFeed {
  runId = $state<string | null>(null);
  /** Lines listed: every line of the run, or those the filter shows. */
  total = $state(0);
  error = $state("");
  finished = $state(false);
  readonly lines = new SvelteMap<number, JobLogEntry>();
  /** Outcomes whose lines are hidden. */
  readonly hidden = new SvelteSet<JobOutcome>();
  /** Media servers whose lines are hidden, by number. */
  readonly hiddenServers = new SvelteSet<number>();
  /** The run's lines per outcome, as its latest event counts them. */
  counts = $state.raw<Partial<Record<JobOutcome, number>>>({});
  /** The targets the run's lines name per outcome; one line can sum up several. */
  targets = $state.raw<Partial<Record<JobOutcome, number>>>({});
  /** The run's lines about each media server, by its number, per outcome. */
  serverCounts = $state.raw<Record<string, Partial<Record<JobOutcome, number>>>>({});
  private view: readonly [number, number] = [0, 0];
  /** The requests in flight, by page. */
  private readonly loading = new SvelteMap<number, AbortController>();
  /** Every line of the run, shown or hidden. */
  private logTotal = 0;

  /** Each outcome the run has logged, with its count, for the log's filters. */
  get groups(): ResultGroup<JobOutcome>[] {
    if (!this.runId) return [];
    return OUTCOMES.filter((outcome) => this.counts[outcome]).map((outcome) => ({
      key: outcome,
      label: outcome,
      count: this.targets[outcome] ?? 0,
      shown: !this.hidden.has(outcome),
      tone: OUTCOME_TONES[outcome],
    }));
  }

  /** Each media server the run's lines are about, with its count, for the log's filters. */
  get serverGroups(): ResultGroup[] {
    if (!this.runId) return [];
    const groups = Object.entries(this.serverCounts).map(([key, outcomes]) => {
      const server = settingsState.server(Number(key));
      return {
        key,
        label: settingsState.serverTitle(Number(key)),
        count: OUTCOMES.reduce((sum, outcome) => sum + (outcomes[outcome] ?? 0), 0),
        shown: !this.hiddenServers.has(Number(key)),
        server: server?.type,
      };
    });
    return orderGroups(
      groups,
      settingsState.servers.map((server) => String(server.id)),
    );
  }

  /** The lines listed, by position; one not held yet is undefined. */
  readonly rows = $derived({
    length: this.total,
    slice: (start: number, end: number) =>
      Array.from({ length: end - start }, (_, offset) => this.lines.get(start + offset)),
  });

  /** Whether any filter hides lines. */
  get filtered(): boolean {
    return this.hidden.size > 0 || this.hiddenServers.size > 0;
  }

  /** Whether the filters show *entry*. */
  private shows(entry: JobLogEntry): boolean {
    return (
      !this.hidden.has(entry.outcome) &&
      (entry.server_id == null || !this.hiddenServers.has(entry.server_id))
    );
  }

  /** Take the line an event adds, and follow the run it names. */
  apply(event: JobLogEvent) {
    if (event.run_id && event.run_id !== this.runId) {
      this.reset();
      this.runId = event.run_id;
    }
    if (event.log_outcomes) this.counts = event.log_outcomes;
    if (event.log_targets) this.targets = event.log_targets;
    if (event.log_servers) this.serverCounts = event.log_servers;
    this.logTotal = Math.max(
      this.logTotal,
      event.log_total ?? (event.log ? this.logTotal + 1 : this.logTotal),
    );
    if (this.filtered) {
      // The counts include the line this event adds, so it is the last shown.
      this.total = this.listed();
      if (event.log && this.shows(event.log)) {
        this.lines.set(this.total - 1, event.log);
      }
    } else {
      if (event.log) this.lines.set(this.logTotal - 1, event.log);
      this.total = Math.max(this.total, this.logTotal);
    }
    if (this.lines.size > 3 * KEEP) this.evict();
  }

  /** Show an outcome's lines again, or hide them, and list the lines anew. */
  toggleOutcome(outcome: JobOutcome) {
    if (!this.hidden.delete(outcome)) this.hidden.add(outcome);
    this.relist();
  }

  /** Show the lines about a media server again, or hide them, and list the lines anew. */
  toggleServer(server: number) {
    if (!this.hiddenServers.delete(server)) this.hiddenServers.add(server);
    this.relist();
  }

  private relist() {
    this.abortLoads();
    this.lines.clear();
    this.error = "";
    this.total = this.filtered ? this.listed() : this.logTotal;
    const [first, end] = this.view;
    const from = Math.max(0, Math.min(first, this.total - (end - first)));
    this.show(from, from + (end - first));
  }

  /** The lines the filters show, by the run's counts. */
  private listed(): number {
    let listed = 0;
    for (const outcome of OUTCOMES) {
      if (this.hidden.has(outcome)) continue;
      listed += this.counts[outcome] ?? 0;
      for (const server of this.hiddenServers) {
        listed -= this.serverCounts[server]?.[outcome] ?? 0;
      }
    }
    return listed;
  }

  /** Lines `first` up to `end` are on screen: fetch those not held, drop far ones. */
  show(first: number, end: number) {
    this.view = [first, end];
    this.evict();
    const runId = this.runId;
    if (!runId) return;
    for (let page = Math.floor(first / PAGE_SIZE); page * PAGE_SIZE < end; page++) {
      const from = Math.max(first, page * PAGE_SIZE);
      const to = Math.min(end, (page + 1) * PAGE_SIZE);
      if (this.loading.has(page) || this.holds(from, to)) continue;
      void this.load(runId, page);
    }
  }

  /** Fetch the lines on screen again after a failed request. */
  retry() {
    this.error = "";
    this.show(...this.view);
  }

  /** Take the run's terminal event: its counts are final, so fetch what is shown again. */
  finish(event: JobLogEvent) {
    this.finished = true;
    if (event.log_outcomes) this.counts = event.log_outcomes;
    if (event.log_targets) this.targets = event.log_targets;
    if (event.log_servers) this.serverCounts = event.log_servers;
    if (event.log_total != null) {
      this.logTotal = event.log_total;
      this.total = this.filtered ? this.listed() : this.logTotal;
      this.truncate();
    }
    // A terminal event guarantees persistence. Discard any earlier page
    // request that may have read the log before its final batch was saved.
    this.abortLoads();
    this.retry();
  }

  reset() {
    this.abortLoads();
    this.lines.clear();
    this.hidden.clear();
    this.hiddenServers.clear();
    this.runId = null;
    this.total = 0;
    this.logTotal = 0;
    this.counts = {};
    this.targets = {};
    this.serverCounts = {};
    this.error = "";
    this.view = [0, 0];
    this.finished = false;
  }

  private abortLoads() {
    for (const request of this.loading.values()) request.abort();
    this.loading.clear();
  }

  private holds(from: number, to: number): boolean {
    for (let ordinal = from; ordinal < to; ordinal++) {
      if (!this.lines.has(ordinal)) return false;
    }
    return true;
  }

  /** Drop lines numbered past what is listed. */
  private truncate() {
    for (const ordinal of this.lines.keys()) {
      if (ordinal >= this.total) this.lines.delete(ordinal);
    }
  }

  private evict() {
    const [first, end] = this.view;
    for (const ordinal of this.lines.keys()) {
      if (ordinal < first - KEEP || ordinal >= end + KEEP) this.lines.delete(ordinal);
    }
  }

  private async load(runId: string, page: number) {
    const request = new AbortController();
    this.loading.set(page, request);
    const outcome =
      this.hidden.size > 0 ? OUTCOMES.filter((shown) => !this.hidden.has(shown)) : undefined;
    const hide_server = this.hiddenServers.size > 0 ? [...this.hiddenServers] : undefined;
    try {
      const result = await getJobLog({
        path: { run_id: runId },
        query: { offset: page * PAGE_SIZE, limit: PAGE_SIZE, outcome, hide_server },
        signal: request.signal,
      });
      if (this.runId !== runId || request.signal.aborted) return;
      for (const [index, entry] of result.items.entries()) {
        const ordinal = result.offset + index;
        if (!this.lines.has(ordinal)) this.lines.set(ordinal, entry);
      }
      // A live run only grows; a finished one's stored log is the whole of it.
      if (this.finished) {
        this.total = result.total;
        this.truncate();
      } else {
        this.total = Math.max(this.total, result.total);
      }
    } catch (error) {
      if (!request.signal.aborted && this.runId === runId) {
        this.error = errorMessage(error, "Could not load the log. Please retry.");
      }
    } finally {
      if (this.loading.get(page) === request) this.loading.delete(page);
    }
  }
}
