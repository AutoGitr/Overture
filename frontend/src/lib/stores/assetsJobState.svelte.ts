import type { AssetsJobEvent } from "../../generated/ws";
import { JobLifecycleState } from "./jobLifecycleState.svelte";

/**
 * An Assets art or theme run: what it decided for each item, and the downloads
 * it queued. `settled` counts the queued downloads that have ended.
 */
export class AssetsJobState extends JobLifecycleState {
  settled = $state(0);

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

  override apply(event: AssetsJobEvent) {
    super.apply(event);
    this.settled = event.settled;
  }

  override reset() {
    super.reset();
    this.settled = 0;
  }
}

export const assetsArtState = new AssetsJobState();
export const assetsThemesState = new AssetsJobState();
