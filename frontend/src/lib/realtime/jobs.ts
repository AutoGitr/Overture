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
import { jobEventErrorMessage, type JobEventErrorLike } from "../utils/errors";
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

const STATUS_HANDLERS = {
  started: "handleStarted",
  progress: "handleProgress",
  completed: "handleCompleted",
  stopped: "handleStopped",
  failed: "handleFailed",
} as const satisfies Record<LifecycleStatus, string>;

/** Say how a run ended; a run that is still going says nothing. */
function announceEnding(
  kind: FollowedKind,
  status: LifecycleStatus,
  data: JobEventErrorLike,
): void {
  const name = JOB_KIND_LABELS[kind];
  const run = `${name.slice(0, 1).toUpperCase()}${name.slice(1)}`;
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
      notify.error(jobEventErrorMessage(data, "See its log in Operations."), {
        title: `${run} failed`,
      });
      break;
    }
    // No default
  }
}

/** Route each job's lifecycle events to the state that follows it. */
// Object.fromEntries types its keys as string, so the cast restores the event
// names; the entries come from the same JOB_STATES and STATUS_HANDLERS as
// JobEventName.
export const JOB_PROJECTION_HANDLERS = Object.fromEntries(
  Object.entries(JOB_STATES).flatMap(([kind, state]) =>
    Object.entries(STATUS_HANDLERS).map(([status, handler]) => [
      `${JOB_EVENT_PREFIXES[kind as FollowedKind]}.${status}`,
      (data: never) => state[handler](data),
    ]),
  ),
) as unknown as Pick<WebSocketHandlerMap, JobEventName>;

/**
 * What *event* has to announce once applied: how a run ended, when it ends a
 * run this client has not yet seen end. A finished run's terminal event is
 * sent again whenever its findings change, such as a Renamer file renamed or
 * an audit row fixed, and a snapshot replays past endings; neither ends a run.
 */
export function jobEventAnnouncement(event: string, data: unknown): (() => void) | null {
  const lifecycle = jobLifecycleOf(event);
  if (!lifecycle) return null;
  const ending = data as JobEventErrorLike & { finished_at?: string | null };
  return ending.finished_at && JOB_STATES[lifecycle.kind].finished_at === ending.finished_at
    ? null
    : () => announceEnding(lifecycle.kind, lifecycle.status, ending);
}

/** Forget the job's last result, as the server announced. */
export function clearJobSnapshot(kind: JobKind): void {
  if (Object.hasOwn(JOB_STATES, kind)) JOB_STATES[kind as FollowedKind].reset();
}

/**
 * Forget the state of every job, or, with *except*, of every job but those
 * kinds, as before a snapshot that restores them.
 */
export function resetJobStates(except: ReadonlySet<string | null> = new Set()): void {
  for (const [kind, state] of Object.entries(JOB_STATES)) {
    if (!except.has(kind)) state.reset();
  }
}

/** Return the job kind and status of a lifecycle event, if a popup follows it. */
export function jobLifecycleOf(
  event: string,
): { kind: FollowedKind; status: LifecycleStatus } | null {
  for (const kind of keysOf(JOB_STATES)) {
    const prefix = `${JOB_EVENT_PREFIXES[kind]}.`;
    if (!event.startsWith(prefix)) continue;
    const status = event.slice(prefix.length);
    if (Object.hasOwn(STATUS_HANDLERS, status)) return { kind, status: status as LifecycleStatus };
  }
  return null;
}
