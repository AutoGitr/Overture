/** State for the job that fixes audit findings and verifies each fix. */
import type { AuditFixEvent } from "../../generated/ws";
import { JobLifecycleState } from "./jobLifecycleState.svelte";

class AuditFixState extends JobLifecycleState<AuditFixEvent> {
  /**
   * Keys of the audit rows this browser asked to fix, until the run ends.
   * A row among them without an outcome yet is still waiting on the server.
   */
  pending = $state<ReadonlySet<string>>(new Set());

  constructor() {
    super({ failureMessage: "Fixing the audit findings failed" });
  }

  override handleCompleted(data: AuditFixEvent) {
    super.handleCompleted(data);
    this.pending = new Set();
  }

  override handleStopped(data: AuditFixEvent) {
    super.handleStopped(data);
    this.pending = new Set();
  }

  override handleFailed(data: AuditFixEvent) {
    super.handleFailed(data);
    this.pending = new Set();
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
