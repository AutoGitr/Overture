/** State for the job that fixes audit findings and verifies each fix. */
import type { JobEvent } from "../../generated/rest/types.gen";
import { JobLifecycleState } from "./jobLifecycleState.svelte";

class AuditFixState extends JobLifecycleState {
  /**
   * Places of the audit findings this browser asked to fix, until the run ends.
   * One among them without an outcome yet is still waiting on the server.
   */
  pending = $state<ReadonlySet<number>>(new Set());

  override apply(event: JobEvent) {
    super.apply(event);
    if (!this.running) this.pending = new Set();
  }

  /** Remember the findings a fix request names, before the server can answer. */
  markSubmitted(places: readonly number[]) {
    this.pending = new Set(places);
  }

  override reset() {
    super.reset();
    this.pending = new Set();
  }
}

export const auditFixState = new AuditFixState();
