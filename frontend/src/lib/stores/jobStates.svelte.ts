/** The state of every job. */
import type { JobKind } from "../../generated/rest/types.gen";
import { assetsArtState, assetsThemesState } from "./assetsJobState.svelte";
import { auditFixState } from "./auditFixState.svelte";
import { auditState } from "./auditState.svelte";
import { JobLifecycleState } from "./jobLifecycleState.svelte";
import { renamerState } from "./renamerState.svelte";

// Jobs whose state is their lifecycle and counters, and nothing more.
export const syncState = new JobLifecycleState();
export const backupState = new JobLifecycleState();
export const catalogSyncState = new JobLifecycleState();

/** The state that follows each kind of job. */
export const JOB_STATES: Readonly<Record<JobKind, JobLifecycleState>> = {
  sync: syncState,
  assets_art: assetsArtState,
  assets_themes: assetsThemesState,
  renamer: renamerState,
  audit: auditState,
  audit_fix: auditFixState,
  catalog_sync: catalogSyncState,
  backup: backupState,
};
