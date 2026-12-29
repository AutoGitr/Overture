import { listOf } from "../utils/plural";
import { OPERATION_TABS, OPERATIONS } from "./operations";
import type { OperationsTab } from "./uiState.svelte";

/**
 * The server's library gate, as the client can see it: one operation runs at
 * a time, and downloads run beside any of them. Knowing the blocker up
 * front lets a tab hold its start button and say why, instead of submitting
 * a run the server refuses.
 */
export const libraryGate = {
  /** Why *tab*'s operation cannot start now, or `null`. */
  blocked(tab: OperationsTab): string | null {
    const running = OPERATION_TABS.filter(
      (other) => other !== tab && OPERATIONS[other].running,
    ).map((other) => OPERATIONS[other].label);
    return running.length > 0 ? `Wait for ${listOf(running)} to finish.` : null;
  },
};
