import type { RealtimeSnapshot } from "../../generated/rest/types.gen";
import { appUpdate } from "../stores/appUpdate.svelte";
import { serverClock } from "../stores/serverClock";
import { serverZone } from "../stores/serverZone.svelte";
import { applyLiveEvent, showSnapshot, type LiveEvent } from "./events";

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

  /** Forget the watermark, so the next snapshot is adopted unconditionally. */
  reset(): void {
    this.epoch = null;
    this.sequence = -1;
  }

  /** Return whether every event up to *snapshot* is already applied. */
  covers(snapshot: RealtimeSnapshot): boolean {
    return this.epoch === snapshot.epoch && this.sequence >= snapshot.sequence;
  }

  /** Adopt a snapshot unless it is strictly behind what is already applied. */
  applySnapshot(snapshot: RealtimeSnapshot): boolean {
    const continuing = this.epoch === snapshot.epoch;
    if (continuing && this.sequence > snapshot.sequence) return false;
    if (continuing) serverClock.observe(snapshot.server_time);
    else serverClock.restart(snapshot.server_time);
    serverZone.current = snapshot.timezone;
    const serverRestarted = this.lastSeenEpoch !== null && this.lastSeenEpoch !== snapshot.epoch;
    this.epoch = snapshot.epoch;
    this.lastSeenEpoch = snapshot.epoch;
    this.sequence = snapshot.sequence;
    showSnapshot(snapshot, continuing);
    appUpdate.observeServer(snapshot.app_version, serverRestarted);
    return true;
  }

  /** Apply the next event, ignoring one from another epoch or already seen. */
  applyEvent(message: LiveEvent): boolean {
    if (message.epoch !== this.epoch || message.sequence <= this.sequence) return false;
    this.sequence = message.sequence;
    applyLiveEvent(message);
    return true;
  }
}

export const realtimeStream = new RealtimeStream();
