import { SvelteSet } from "svelte/reactivity";
import type { ServerType } from "../../generated/rest/types.gen";
import { getJobResults } from "../../generated/rest/sdk.gen";
import { errorMessage } from "../utils/errors";
import { orderGroups, type ResultGroup } from "../utils/operations/resultGroups";
import type { JobEnvelope } from "../../generated/ws";
import { JobLifecycleState } from "./jobLifecycleState.svelte";

/** An item collected by a job, marked selected for follow-up actions. */
export type Selectable<TItem> = TItem & { selected: boolean };

/**
 * The groups a finding belongs to, as `[key, label]` pairs, with the kind of
 * media server a server's group is about.
 */
type ResultGroupsOf<TItem> = (
  item: TItem,
) => (readonly [key: string, label: string, server?: ServerType])[];

/** How one collecting job groups and selects its findings. */
type CollectingJobConfig<TItem> = {
  /** The kinds a finding is shown or hidden by, such as its type and status. */
  groupsOf: ResultGroupsOf<TItem>;
  /** Group keys in the order their filters are offered; others follow by label. */
  groupOrder: readonly string[];
  /** Optional predicate choosing which kept findings start selected; all by default. */
  preselect?: (item: TItem) => boolean;
  /**
   * Optional predicate telling whether a finding can still be acted on; all
   * by default. Settled findings stay listed but never count as selected.
   */
  actionable?: (item: TItem) => boolean;
};

/**
 * A collecting job's events bring the findings made since the last one, and
 * say how many the run has stored with them.
 */
type CollectingJobEvent<TItem> = JobEnvelope & {
  results_total: number;
  results: TItem[];
};

/**
 * Shared state for jobs that stream a list of findings.
 *
 * Every finding of the run is held, so a selection and the actions on it
 * cover the whole run. Live batches continue the list while they follow on
 * from it; otherwise, and once the run ends, the stored findings are fetched
 * whole.
 *
 * Hiding a group hides its findings from the list and from every action:
 * what is selected is what is shown and checked, and a hidden finding keeps
 * its check for when it is shown again.
 */
export class CollectingJobState<TItem> extends JobLifecycleState {
  /** Every finding of the run, in the order found. */
  items = $state.raw<Selectable<TItem>[]>([]);
  /** Findings the run has stored, which can exceed `items` until they are fetched. */
  found = $state(0);
  /** The stored findings are being fetched. */
  loading = $state(false);
  loadError = $state("");
  /** Keys of the groups whose findings are hidden. */
  readonly hidden = new SvelteSet<string>();
  /** The findings shown, in order, with their positions in `items`. */
  readonly shown = $derived(
    this.items.flatMap((item, index) => (this.isShown(item) ? [{ index, item }] : [])),
  );
  /** Every group the findings fall into, with how many each holds. */
  readonly groups = $derived.by(() => {
    const groups: Record<string, ResultGroup> = {};
    for (const item of this.items) {
      for (const [key, label, server] of this.collecting.groupsOf(item)) {
        (groups[key] ??= { key, label, count: 0, shown: !this.hidden.has(key), server }).count++;
      }
    }
    return orderGroups(Object.values(groups), this.collecting.groupOrder);
  });

  /** The run followed; empty until an event names one. */
  private runId = "";
  private request: AbortController | null = null;

  private readonly collecting: CollectingJobConfig<TItem>;
  /** Index of the finding toggled last, where a range selection starts. */
  private anchor: number | null = null;

  constructor(config: CollectingJobConfig<TItem>) {
    super();
    this.collecting = config;
  }

  /** Whether a finding can still be acted on. */
  isActionable(item: TItem): boolean {
    return this.collecting.actionable?.(item) ?? true;
  }

  /** Whether no hidden group holds the finding. */
  isShown(item: TItem): boolean {
    return this.collecting.groupsOf(item).every(([key]) => !this.hidden.has(key));
  }

  /** Shown findings that can still be acted on. */
  get actionableItems(): Selectable<TItem>[] {
    return this.items.filter((item) => this.isActionable(item) && this.isShown(item));
  }

  /** Shown, selected findings that can still be acted on. */
  get selectedItems(): Selectable<TItem>[] {
    return this.actionableItems.filter((item) => item.selected);
  }

  /** Checked findings that hidden groups keep out of every action for now. */
  get hiddenSelectedCount(): number {
    return this.items.filter(
      (item) => item.selected && this.isActionable(item) && !this.isShown(item),
    ).length;
  }

  /** Show a hidden group's findings, or hide a shown group's. */
  toggleGroup(key: string) {
    if (!this.hidden.delete(key)) this.hidden.add(key);
    this.anchor = null;
  }

  /**
   * Toggle one finding. With *extend*, every shown, actionable finding from
   * the one toggled last up to this one takes the same new state, like a
   * shift-click.
   */
  toggle(index: number, extend = false) {
    const target = this.items[index];
    if (!target || !this.isActionable(target)) return;
    const selected = !target.selected;
    const anchor = extend ? (this.anchor ?? index) : index;
    const from = Math.min(anchor, index);
    const to = Math.max(anchor, index);
    this.items = this.items.map((item, position) =>
      position >= from && position <= to && this.isActionable(item) && this.isShown(item)
        ? { ...item, selected }
        : item,
    );
    this.anchor = index;
  }

  /** Choose each shown, actionable finding, or clear them all, also those hidden. */
  setSelected(selected: boolean) {
    this.items = this.items.map((item) =>
      !selected || (this.isActionable(item) && this.isShown(item)) ? { ...item, selected } : item,
    );
  }

  /** Take what an event says, and the findings it brings or leaves to fetch. */
  override apply(event: CollectingJobEvent<TItem>) {
    super.apply(event);
    if (event.run_id !== this.runId) {
      this.clearFindings();
      this.runId = event.run_id;
    }
    this.found = event.results_total;
    const missing = this.found - this.items.length;
    if (!this.running) {
      // What a run stored is final once it ended, and can have changed since.
      void this.load();
    } else if (!this.loading && missing > 0) {
      if (missing === event.results.length) {
        this.items = [...this.items, ...this.selectable(event.results)];
      } else void this.load();
    }
  }

  override reset() {
    super.reset();
    this.clearFindings();
  }

  /** Fetch the stored findings again after a failed request. */
  retry() {
    void this.load();
  }

  private async load() {
    this.request?.abort();
    this.request = new AbortController();
    const { signal } = this.request;
    this.loading = true;
    this.loadError = "";
    const held = this.items.length;
    try {
      const result = await getJobResults({ path: { run_id: this.runId }, signal });
      if (signal.aborted) return;
      // eslint-disable-next-line @typescript-eslint/consistent-type-assertions -- The server stores each kind of run's rows as the models its typed events carry, in one untyped list.
      this.items = this.selectable(result.items as TItem[], this.items);
    } catch (error) {
      if (signal.aborted) return;
      this.loadError = errorMessage(error, "Could not load the results. Please retry.");
      return;
    } finally {
      if (!signal.aborted) this.loading = false;
    }
    // Batches stored while the request was answered are fetched too, as long
    // as each request still brings more.
    if (this.running && this.items.length < this.found && this.items.length > held) {
      void this.load();
    }
  }

  private clearFindings() {
    this.request?.abort();
    this.request = null;
    this.runId = "";
    this.found = 0;
    this.items = [];
    this.hidden.clear();
    this.anchor = null;
    this.loading = false;
    this.loadError = "";
  }

  /**
   * Mark findings selected as configured. Passing the findings `held` of the
   * same stored run keeps their checks: a run stores its findings in order,
   * so the one at a position is the one held there.
   */
  private selectable(items: TItem[], held: Selectable<TItem>[] = []): Selectable<TItem>[] {
    const preselect = this.collecting.preselect ?? (() => true);
    // New rows shift positions, so a range never starts from an old one.
    this.anchor = null;
    return items.map((item, index) => ({
      ...item,
      selected: this.isActionable(item) && (held[index]?.selected ?? preselect(item)),
    }));
  }
}
