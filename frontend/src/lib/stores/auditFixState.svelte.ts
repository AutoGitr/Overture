/** State for the job that fixes audit findings and verifies each fix. */
import type { JobEnvelope } from "../../generated/ws";
import { JobLifecycleState } from "./jobLifecycleState.svelte";

class AuditFixState extends JobLifecycleState {
  /**
   * Keys of the audit rows this browser asked to fix, until the run ends.
   * A row among them without an outcome yet is still waiting on the server.
   */
  pending = $state<ReadonlySet<string>>(new Set());

  override apply(event: JobEnvelope) {
    super.apply(event);
    if (!this.running) this.pending = new Set();
  }

  /** Remember the rows a fix request names, before the server can answer. */
  markSubmitted(rowKeys: string[]) {
    this.pending = new Set(rowKeys);
  }

  override reset() {
    super.reset();
    this.pending = new Set();
  }
}

export const auditFixState = new AuditFixState();
