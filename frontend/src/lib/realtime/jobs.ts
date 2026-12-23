import {
  JOB_EVENT_PREFIXES,
  JOB_KIND_LABELS,
  type JobKind,
  type LifecycleStatus,
  type WebSocketHandlerMap,
} from "../../generated/ws";
import { renamerState } from "../stores/renamerState.svelte";
import { assetsArtState, assetsThemesState } from "../stores/assetsJobState.svelte";
import { backupState, catalogSyncState, syncState } from "../stores/jobStates.svelte";
import { auditFixState } from "../stores/auditFixState.svelte";
import { notify } from "../stores/notificationState.svelte";
import { auditState } from "../stores/auditState.svelte";
import { hasKey } from "../utils/guards";
import { keysOf } from "../utils/records";

/** Every job a popup follows, by its kind. Downloads are tracked per item. */
export const JOB_STATES = {
  sync: syncState,
  assets_art: assetsArtState,
  assets_themes: assetsThemesState,
  renamer: renamerState,
  audit: auditState,
  audit_fix: auditFixState,
  catalog_sync: catalogSyncState,
  backup: backupState,
} as const;

type FollowedKind = keyof typeof JOB_STATES;
type JobEventName = {
  [Kind in FollowedKind]: `${(typeof JOB_EVENT_PREFIXES)[Kind]}.${LifecycleStatus}`;
}[FollowedKind];

const LIFECYCLE_STATUSES = [
  "started",
  "progress",
  "completed",
  "stopped",
  "failed",
] as const satisfies LifecycleStatus[];

/** The job each lifecycle event is about, by the event's name. */
const EVENT_KINDS: ReadonlyMap<string, FollowedKind> = new Map(
  keysOf(JOB_STATES).flatMap((kind) =>
    LIFECYCLE_STATUSES.map((status) => [`${JOB_EVENT_PREFIXES[kind]}.${status}`, kind] as const),
  ),
);

/** Route each job's lifecycle events to the state that follows it. */
// eslint-disable-next-line @typescript-eslint/consistent-type-assertions -- TypeScript cannot follow an object built key by key; JobEventName names the keys from the same records.
export const JOB_PROJECTION_HANDLERS = Object.fromEntries(
  Array.from(EVENT_KINDS, ([event, kind]) => [
    event,
    (data: never) => JOB_STATES[kind].apply(data),
  ]),
) as unknown as Pick<WebSocketHandlerMap, JobEventName>;

/** The job a lifecycle event is about, if a popup follows it. */
export function followedKind(event: string): FollowedKind | undefined {
  return EVENT_KINDS.get(event);
}

/** Say how a job's latest run ended; a run that is still going says nothing. */
export function announceEnding(kind: FollowedKind): void {
  const name = JOB_KIND_LABELS[kind];
  const run = `${name.slice(0, 1).toUpperCase()}${name.slice(1)}`;
  const { status, error } = JOB_STATES[kind];
  switch (status) {
    case "completed": {
      notify.success(`${run} finished.`);
      break;
    }
    case "stopped": {
      notify.info(`${run} stopped.`);
      break;
    }
    case "failed": {
      notify.error(error ?? "See its log in Operations.", { title: `${run} failed` });
      break;
    }
    // No default
  }
}

/** Forget the job's last result, as the server announced. */
export function clearJobSnapshot(kind: JobKind): void {
  if (hasKey(JOB_STATES, kind)) JOB_STATES[kind].reset();
}

/**
 * Forget the state of every job, or, with *except*, of every job but those
 * kinds, as before a snapshot that restores them.
 */
export function resetJobStates(except: ReadonlySet<string | undefined> = new Set()): void {
  for (const [kind, state] of Object.entries(JOB_STATES)) {
    if (!except.has(kind)) state.reset();
  }
}
