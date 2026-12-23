/** Jobs whose state is their lifecycle and counters, and nothing more. */
import { JobLifecycleState } from "./jobLifecycleState.svelte";

export const syncState = new JobLifecycleState();
export const backupState = new JobLifecycleState();
export const catalogSyncState = new JobLifecycleState();
