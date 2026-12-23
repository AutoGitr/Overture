import {
  isServerWebSocketMessage,
  routeServerWebSocketMessage,
  type RealtimeSnapshot,
  type ServerWebSocketDataMessage,
  type WebSocketHandlerMap,
} from "../../generated/ws";
import { artPreviewState } from "../stores/artPreviewState.svelte";
import { downloadState } from "../stores/downloadState.svelte";
import { mediaServerState } from "../stores/mediaServerState.svelte";
import { invalidateSchedules } from "../rest/cache";
import { storeCatalogStatus } from "./cache";
import {
  announceEnding,
  clearJobSnapshot,
  followedKind,
  JOB_PROJECTION_HANDLERS,
  JOB_STATES,
  resetJobStates,
} from "./jobs";

const PROJECTION_HANDLERS: WebSocketHandlerMap = {
  "realtime.snapshot": () => {},
  "collections.changed": () => {},
  "collection.updated": () => {},
  "collection.monitored": () => {},
  ...JOB_PROJECTION_HANDLERS,
  "download.started": (data) => downloadState.handleStarted(data),
  "download.progress": (data) => downloadState.handleProgress(data),
  "download.completed": (data) => {
    downloadState.handleFinished(data);
    // A file already in place brings no new art for a preview to wait for.
    if (data.unchanged) artPreviewState.jobEnded(data.job.id);
  },
  "download.cancelled": (data) => {
    downloadState.handleFinished(data);
    artPreviewState.jobEnded(data.job.id);
  },
  "download.failed": (data) => {
    downloadState.handleFailed(data);
    artPreviewState.jobEnded(data.job.id);
  },
  "library.item.upserted": () => {},
  "library.item.removed": () => {},
  "library.items.changed": () => {},
  "catalog.updated": (data) => storeCatalogStatus(data),
  "item.updated": () => {},
  "job.snapshot.cleared": (data) => {
    clearJobSnapshot(data.kind);
  },
  "schedules.changed": (data) => void invalidateSchedules(data.kind),
  "media-server.status": (data) => mediaServerState.store(data),
};

/**
 * Apply a live message, and announce the run it ends. A finished run's last
 * event is sent again whenever its findings change, such as a Renamer file
 * renamed or an audit row fixed, which ends no run.
 */
export function projectRealtimeMessage(message: ServerWebSocketDataMessage): void {
  const kind = followedKind(message.event);
  const lastEnding = kind && JOB_STATES[kind].finished_at;
  routeServerWebSocketMessage(message, PROJECTION_HANDLERS);
  if (kind && JOB_STATES[kind].finished_at !== lastEnding) announceEnding(kind);
}

export function resetRealtimeProjection(): void {
  resetJobStates();
  downloadState.replaceSnapshot([]);
  downloadState.clearTransientFailures();
  artPreviewState.reset();
}

/**
 * Adopt a snapshot. One from a new epoch replaces everything the client
 * showed. One that continues the current epoch resumes the jobs it names, so
 * a run's log survives a brief reconnect, and forgets the jobs it no longer
 * names, whose result was cleared meanwhile.
 */
export function projectRealtimeSnapshot(snapshot: RealtimeSnapshot, continuing: boolean): void {
  if (continuing) {
    resetJobStates(new Set(snapshot.jobs.map((job) => followedKind(job.event))));
  } else {
    resetRealtimeProjection();
  }
  downloadState.replaceSnapshot(snapshot.downloads);

  for (const job of snapshot.jobs) {
    // A snapshot's job entry pairs an event name with that event's payload,
    // as the server recorded it, but types the two apart.
    const message: unknown = {
      epoch: snapshot.epoch,
      sequence: snapshot.sequence,
      event: job.event,
      data: job.data,
    };
    if (isServerWebSocketMessage(message) && message.event !== "ping") {
      routeServerWebSocketMessage(message, PROJECTION_HANDLERS);
    }
  }
}
