import { mediaServerState } from "../stores/mediaServerState.svelte";
import type {
  DownloadJobEvent,
  DownloadStatus,
  RealtimeSnapshot,
  ServerWebSocketDataMessage,
} from "../../generated/ws";
import { applyRestCachePolicy, refreshRemovedDownloadTargets, storeCatalogStatus } from "./cache";
import { projectRealtimeMessage, projectRealtimeSnapshot } from "./projector";
import { serverClock } from "../stores/serverClock";
import { appUpdate } from "../stores/appUpdate.svelte";
import { serverZone } from "../stores/serverZone.svelte";

const ACTIVE_DOWNLOAD_STATUSES: ReadonlySet<DownloadStatus> = new Set([
  "pending",
  "started",
  "progress",
]);

type DownloadMessage = Extract<ServerWebSocketDataMessage, { event: `download.${string}` }>;

function isDownloadMessage(message: ServerWebSocketDataMessage): message is DownloadMessage {
  return message.event.startsWith("download.");
}

/** Keep the server clock as current as the time a job's latest log line was stamped. */
function observeLoggedTime({ data }: ServerWebSocketDataMessage): void {
  const at = data && "log" in data ? data.log?.at : undefined;
  if (at) serverClock.observe(at);
}

/**
 * How far this client has followed the server's event stream.
 *
 * The ordering watermark belongs to the connection lifetime, independent of
 * REST cache eviction and which views are currently mounted.
 */
class RealtimeStream {
  private epoch: string | null = null;
  private lastSeenEpoch: string | null = null;
  private sequence = -1;
  private downloads: DownloadJobEvent[] = [];

  /** Return whether a snapshot for this epoch has been applied. */
  isSynced(epoch: string): boolean {
    return this.epoch === epoch;
  }

  /** Forget the watermark, so the next snapshot is adopted unconditionally. */
  reset(): void {
    this.epoch = null;
    this.sequence = -1;
    this.downloads = [];
  }

  /** Return whether every event up to *snapshot* is already applied. */
  covers(snapshot: RealtimeSnapshot): boolean {
    return this.epoch === snapshot.epoch && this.sequence >= snapshot.sequence;
  }

  /** Adopt a snapshot unless it is strictly behind what is already applied. */
  applySnapshot(snapshot: RealtimeSnapshot): boolean {
    if (this.epoch === snapshot.epoch && this.sequence > snapshot.sequence) return false;
    const continuing = this.epoch === snapshot.epoch;
    if (continuing) serverClock.observe(snapshot.server_time);
    else serverClock.restart(snapshot.server_time);
    serverZone.current = snapshot.timezone;
    const previous = this.downloads;
    const serverRestarted = this.lastSeenEpoch !== null && this.lastSeenEpoch !== snapshot.epoch;
    this.epoch = snapshot.epoch;
    this.lastSeenEpoch = snapshot.epoch;
    this.sequence = snapshot.sequence;
    this.downloads = snapshot.downloads;
    projectRealtimeSnapshot(snapshot, continuing);
    refreshRemovedDownloadTargets(previous, this.downloads);
    storeCatalogStatus(snapshot.catalog_status);
    mediaServerState.storeAll(snapshot.media_servers);
    appUpdate.observeServer(snapshot.app_version, serverRestarted);
    return true;
  }

  /** Apply the next event, ignoring one from another epoch or already seen. */
  applyEvent(message: ServerWebSocketDataMessage): boolean {
    if (message.epoch !== this.epoch || message.sequence <= this.sequence) return false;
    this.sequence = message.sequence;
    observeLoggedTime(message);
    this.trackDownload(message);
    projectRealtimeMessage(message);
    applyRestCachePolicy(message);
    return true;
  }

  /** Keep the active download set current between snapshots. */
  private trackDownload(message: ServerWebSocketDataMessage): void {
    if (!isDownloadMessage(message)) return;
    const event = message.data;
    const remaining = this.downloads.filter((job) => job.job.id !== event.job.id);
    this.downloads = ACTIVE_DOWNLOAD_STATUSES.has(event.job.status)
      ? [...remaining, event]
      : remaining;
  }
}

export const realtimeStream = new RealtimeStream();
