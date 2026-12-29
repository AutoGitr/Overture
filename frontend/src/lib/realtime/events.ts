import { getCatalogStatusOptions } from "../../generated/rest/@tanstack/svelte-query.gen";
import type {
  ApiTag,
  CatalogStatus,
  JobEvent,
  JobKind,
  RealtimeSnapshot,
  WebSocketEvents,
} from "../../generated/rest/types.gen";
import {
  invalidateCollectionLinks,
  invalidateReconnectData,
  invalidateSeasons,
  invalidateTags,
  removeLibraryItems,
  setLibraryItemsMonitored,
  upsertLibraryItem,
} from "../rest/cache";
import { queryClient } from "../rest/queryClient";
import { goToLibrary, routedItemId } from "../router/routes";
import { downloadState } from "../stores/downloadState.svelte";
import { mediaServerState } from "../stores/mediaServerState.svelte";
import { realtimeConnectionState } from "../stores/realtimeConnectionState.svelte";
import { serverClock } from "../stores/serverClock";
import { uiState } from "../stores/uiState.svelte";
import { hasKey, isNumber, isRecord, isString } from "../utils/guards";
import { keysOf } from "../utils/records";
import { JOB_STATES } from "../stores/jobStates.svelte";
import { announceEnding } from "./jobs";

/** An event the page follows; the connection itself uses the other two. */
type EventName = Exclude<keyof WebSocketEvents, "ping" | "realtime.snapshot">;

/** A message of the live stream, its data typed by its event. */
type StreamMessage<Event extends keyof WebSocketEvents> = {
  [Name in Event]: {
    event: Name;
    data: WebSocketEvents[Name];
    epoch: string;
    sequence: number;
  };
}[Event];

export type LiveEvent<Event extends EventName = EventName> = StreamMessage<Event>;

/** What the server sends; a ping only shows that the connection is alive. */
export type ServerMessage = StreamMessage<"realtime.snapshot"> | LiveEvent | { event: "ping" };

/** The data each kind of run changes, which is stale once the run has ended. */
const CHANGED_BY_RUN: Partial<Record<JobKind, readonly ApiTag[]>> = {
  // A sync can store or remove items, which TMDB's answers name.
  sync: ["library", "collections", "tmdb"],
  assets_art: ["library"],
  assets_themes: ["library", "collections"],
  backup: ["backups"],
};

/**
 * Follow a run, and act on its end. A finished run's last event is sent again
 * whenever its findings change, such as an audit row fixed, which ends no run.
 */
function followRun(event: JobEvent): void {
  // A newer server can run a kind this build does not know.
  if (!hasKey(JOB_STATES, event.kind)) return;
  if (event.log) serverClock.observe(event.log.at);
  const state = JOB_STATES[event.kind];
  const lastEnd = state.finished_at;
  state.apply(event);
  if (state.running || state.finished_at === lastEnd) return;
  announceEnding(event.kind);
  void invalidateTags(CHANGED_BY_RUN[event.kind] ?? []);
}

function storeCatalogStatus(status: CatalogStatus): void {
  queryClient.setQueryData(getCatalogStatusOptions().queryKey, status);
}

/** What each event changes: the state that follows it, then the cached answers. */
const HANDLERS: { [Event in EventName]: (data: WebSocketEvents[Event]) => void } = {
  job: followRun,
  "job.snapshot.cleared": ({ kind }) => JOB_STATES[kind].reset(),
  download: (event) => downloadState.apply(event),
  "media-server.status": (status) => mediaServerState.store(status),
  "schedules.changed": () => void invalidateTags(["schedules"]),
  "catalog.updated": (status) => {
    storeCatalogStatus(status);
    void invalidateReconnectData().catch((error: unknown) =>
      realtimeConnectionState.refreshFailed(error),
    );
  },
  "collections.changed": () => {
    void invalidateTags(["collections", "catalog"]);
    void invalidateCollectionLinks();
  },
  "collection.updated": ({ titles }) => {
    void invalidateTags(["collections", "catalog"]);
    if (titles) void invalidateCollectionLinks();
  },
  "library.item.upserted": ({ item }) => {
    upsertLibraryItem(item);
    void invalidateSeasons(item.id);
  },
  "library.items.monitored": setLibraryItemsMonitored,
  "library.items.removed": ({ item_ids }) => {
    const openId = routedItemId();
    if (openId !== null && item_ids.includes(openId)) goToLibrary(uiState.sidebarTab);
    removeLibraryItems(item_ids);
  },
};

/** Whether *value* is a message this build knows; a newer server can send others. */
export function isServerMessage(value: unknown): value is ServerMessage {
  if (!isRecord(value) || !isString(value.event)) return false;
  if (value.event === "ping") return true;
  return (
    (value.event === "realtime.snapshot" || hasKey(HANDLERS, value.event)) &&
    isString(value.epoch) &&
    isNumber(value.sequence) &&
    "data" in value
  );
}

/** Apply a live event to everything on the page that follows it. */
export function applyLiveEvent<Event extends EventName>(message: LiveEvent<Event>): void {
  HANDLERS[message.event](message.data);
}

/**
 * Show what a snapshot holds. One that continues the stream this page follows
 * resumes the jobs it names, so a run's log survives a brief reconnect; any
 * other job is forgotten, as its result was cleared meanwhile.
 */
export function showSnapshot(snapshot: RealtimeSnapshot, continuing: boolean): void {
  const jobs = snapshot.jobs.filter(({ kind }) => hasKey(JOB_STATES, kind));
  const resumed = new Set(continuing ? jobs.map(({ kind }) => kind) : []);
  for (const kind of keysOf(JOB_STATES)) {
    if (!resumed.has(kind)) JOB_STATES[kind].reset();
  }
  for (const job of jobs) JOB_STATES[job.kind].apply(job);
  downloadState.replaceSnapshot(snapshot.downloads);
  storeCatalogStatus(snapshot.catalog_status);
  mediaServerState.storeAll(snapshot.media_servers);
}

/** Forget every job and download, as when the session ends. */
export function forgetLiveState(): void {
  for (const state of Object.values(JOB_STATES)) state.reset();
  downloadState.replaceSnapshot([]);
}
