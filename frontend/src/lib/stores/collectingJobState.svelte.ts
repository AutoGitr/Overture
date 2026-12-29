import { SvelteSet } from "svelte/reactivity";
import type { FindingSelection, JobEvent } from "../../generated/rest/types.gen";
import { getJobResults } from "../../generated/rest/sdk.gen";
import { errorMessage } from "../utils/errors";
import { orderGroups, type ResultGroup } from "../utils/operations/resultGroups";
import type { Tone } from "../utils/tone";
import { JobLifecycleState } from "./jobLifecycleState.svelte";

/** A finding, its place in the run's results, and whether it is chosen to act on. */
export type Selectable<TItem> = TItem & { place: number; selected: boolean };

/**
 * The groups a finding belongs to, as `[key, label]` pairs, with the kind of
 * media server a server's group is about.
 */
type ResultGroupsOf<TItem> = (
  item: TItem,
) => (readonly [key: string, label: string, tone?: Tone])[];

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
  /** The findings shown, in order. */
  readonly shown = $derived(this.items.filter((item) => this.isShown(item)));
  /** Every group the findings fall into, with how many each holds. */
  readonly groups = $derived.by(() => {
    const groups: Record<string, ResultGroup> = {};
    for (const item of this.items) {
      for (const [key, label, tone] of this.collecting.groupsOf(item)) {
        (groups[key] ??= { key, label, count: 0, shown: !this.hidden.has(key), tone }).count++;
      }
    }
    return orderGroups(Object.values(groups), this.collecting.groupOrder);
  });

  private request: AbortController | null = null;

  private readonly collecting: CollectingJobConfig<TItem>;
  /** Place of the finding toggled last, where a range selection starts. */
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

  /** Name *findings* of the run shown, for a request to act on them. */
  selection(findings: readonly Selectable<TItem>[]): FindingSelection {
    return { run_id: this.run_id, findings: findings.map((finding) => finding.place) };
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
  toggle(place: number, extend = false) {
    const target = this.items[place];
    if (!target || !this.isActionable(target)) return;
    const selected = !target.selected;
    const anchor = extend ? (this.anchor ?? place) : place;
    const from = Math.min(anchor, place);
    const to = Math.max(anchor, place);
    this.items = this.items.map((item) =>
      item.place >= from && item.place <= to && this.isActionable(item) && this.isShown(item)
        ? { ...item, selected }
        : item,
    );
    this.anchor = place;
  }

  /** Choose each shown, actionable finding, or clear them all, also those hidden. */
  setSelected(selected: boolean) {
    this.items = this.items.map((item) =>
      !selected || (this.isActionable(item) && this.isShown(item)) ? { ...item, selected } : item,
    );
  }

  /** Take what an event says, and the findings it brings or leaves to fetch. */
  override apply(event: JobEvent) {
    if (event.run_id !== this.run_id) this.clearFindings();
    super.apply(event);
    this.found = event.results_total;
    const missing = this.found - this.items.length;
    if (!this.running) {
      // What a run stored is final once it ended, and can have changed since.
      void this.load();
    } else if (!this.loading && missing > 0) {
      if (missing === event.results.length) {
        this.items = [...this.items, ...this.selectable(event.results, this.items.length)];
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
      const result = await getJobResults({ path: { run_id: this.run_id }, signal });
      if (signal.aborted) return;
      this.items = this.selectable(result.items);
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
    this.found = 0;
    this.items = [];
    this.hidden.clear();
    this.anchor = null;
    this.loading = false;
    this.loadError = "";
  }

  /**
   * Take findings the run stored from the place `first` on. One already held
   * keeps its check; a new one is selected as configured.
   */
  private selectable(found: readonly unknown[], first = 0): Selectable<TItem>[] {
    // eslint-disable-next-line @typescript-eslint/consistent-type-assertions -- A run finds what its kind of job looks for, which the API names only as a finding.
    const items = found as TItem[];
    const preselect = this.collecting.preselect ?? (() => true);
    // New rows shift positions, so a range never starts from an old one.
    this.anchor = null;
    return items.map((item, index) => ({
      ...item,
      place: first + index,
      selected: this.isActionable(item) && (this.items[first + index]?.selected ?? preselect(item)),
    }));
  }
}
