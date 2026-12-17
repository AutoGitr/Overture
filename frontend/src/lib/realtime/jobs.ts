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
import { jobEventErrorMessage } from "../utils/errors";
import { hasKey, isRecord } from "../utils/guards";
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
function announceEnding(kind: FollowedKind, status: LifecycleStatus, data: unknown): void {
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
// eslint-disable-next-line @typescript-eslint/consistent-type-assertions -- TypeScript cannot follow an object built key by key; JobEventName names the keys from the same records.
export const JOB_PROJECTION_HANDLERS = Object.fromEntries(
  keysOf(JOB_STATES).flatMap((kind) =>
    Object.entries(STATUS_HANDLERS).map(([status, handler]) => [
      `${JOB_EVENT_PREFIXES[kind]}.${status}`,
      (data: never) => JOB_STATES[kind][handler](data),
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
  const finished = isRecord(data) && data.finished_at;
  return finished && JOB_STATES[lifecycle.kind].finished_at === finished
    ? null
    : () => announceEnding(lifecycle.kind, lifecycle.status, data);
}

/** Forget the job's last result, as the server announced. */
export function clearJobSnapshot(kind: JobKind): void {
  if (hasKey(JOB_STATES, kind)) JOB_STATES[kind].reset();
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
    if (hasKey(STATUS_HANDLERS, status)) return { kind, status };
  }
  return null;
}
