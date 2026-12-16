import type { AssetsArtJobEvent, AssetsThemesJobEvent } from "../../generated/ws";
import { JobLifecycleState } from "./jobLifecycleState.svelte";

/**
 * An Assets art or theme run: what it decided for each item, and the downloads
 * it queued. `settled` counts the queued downloads that have ended.
 */
export class AssetsJobState<
  T extends AssetsArtJobEvent | AssetsThemesJobEvent,
> extends JobLifecycleState<T> {
  settled = $state(0);

  constructor(failureMessage: string) {
    super({ failureMessage });
  }

  /** The queued downloads that are still waiting or running. */
  get unsettled(): number {
    return this.count("Queued") - this.settled;
  }

  /** How much of the run has ended: a target with a queued download ends with it. */
  override get progress(): number {
    return this.total ? ((this.done - this.unsettled) / this.total) * 100 : 0;
  }

  /** Whether deciding is over and the run is waiting for its downloads to settle. */
  get downloading(): boolean {
    return this.running && this.total !== null && this.done >= this.total && this.unsettled > 0;
  }

  protected override absorb(data: T): void {
    this.settled = data.settled ?? this.settled;
  }

  protected override resetLifecycle() {
    super.resetLifecycle();
    this.settled = 0;
  }
}

export const assetsArtState = new AssetsJobState<AssetsArtJobEvent>("Art matching failed");
export const assetsThemesState = new AssetsJobState<AssetsThemesJobEvent>("Theme matching failed");
