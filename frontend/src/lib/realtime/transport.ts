import type { RealtimeSnapshot } from "../../generated/rest/types.gen";
import { invalidateReconnectData } from "../rest/cache";
import { reportUnauthorized } from "../rest/transport";
import { realtimeConnectionState } from "../stores/realtimeConnectionState.svelte";
import { errorMessage } from "../utils/errors";
import { loadRealtimeSnapshot } from "./bootstrap";
import { isServerMessage, type LiveEvent } from "./events";
import { realtimeStream } from "./stream";

const MIN_RECONNECT_DELAY = 1000;
const MAX_RECONNECT_DELAY = 60_000;
const IDLE_TIMEOUT = 45_000;
const FALLBACK_INTERVAL = 5000;
/** How long a new connection may take to bring its snapshot. */
const SNAPSHOT_TIMEOUT = 15_000;
/**
 * The least time between two updates of the page. A run reports every target
 * it is done with, far faster than a page can draw them one by one.
 */
const APPLY_INTERVAL = 100;

class RealtimeTransport {
  private socket: WebSocket | null = null;
  private reconnectDelay = MIN_RECONNECT_DELAY;
  private timeoutId: ReturnType<typeof setInterval> | null = null;
  private fallbackId: ReturnType<typeof setInterval> | null = null;
  private reconnectId: ReturnType<typeof setTimeout> | null = null;
  private snapshotController: AbortController | null = null;
  private lastMessage = 0;
  /** Events received and not applied yet, in order. */
  private pending: LiveEvent[] = [];
  private appliedAt = -Infinity;
  private applyId: ReturnType<typeof setTimeout> | null = null;
  private running = false;

  connect(): void {
    if (this.socket) return;
    this.running = true;
    this.startFallbackLoop();

    const protocol = location.protocol === "https:" ? "wss:" : "ws:";
    const url = `${protocol}//${location.host}/ws`;

    let socket: WebSocket;
    try {
      socket = new WebSocket(url);
      this.socket = socket;
      this.lastMessage = Date.now();
      this.startTimeout();
    } catch {
      this.scheduleReconnect();
      return;
    }

    socket.addEventListener("message", (event: MessageEvent<string>) => {
      if (this.socket !== socket) return;
      try {
        const message: unknown = JSON.parse(event.data);
        if (!isServerMessage(message)) return;
        this.lastMessage = Date.now();
        if (message.event === "ping") return;
        if (message.event === "realtime.snapshot") {
          this.applyPending();
          this.applySnapshot(message.data);
        } else this.receive(message);
      } catch {
        this.rejectUpdate();
      }
    });

    socket.addEventListener("close", (event: CloseEvent) => {
      if (this.socket !== socket) return;
      this.applyPending();
      this.socket = null;
      this.stopTimeout();
      realtimeConnectionState.connected = false;
      if (event.code === 4001) {
        this.disconnect();
        reportUnauthorized();
        return;
      }
      this.scheduleReconnect();
    });

    socket.addEventListener("error", () => {
      socket.close();
    });
  }

  disconnect(): void {
    this.running = false;
    this.stopTimeout();
    this.stopFallbackLoop();
    this.stopReconnect();
    const socket = this.socket;
    this.socket = null;
    socket?.close();
    this.snapshotController?.abort();
    this.snapshotController = null;
    this.reconnectDelay = MIN_RECONNECT_DELAY;
    this.takePending();
    this.appliedAt = -Infinity;
    realtimeStream.reset();
    realtimeConnectionState.reset();
  }

  async retry(): Promise<void> {
    this.stopReconnect();
    this.connect();
    await this.refreshSnapshot();
  }

  private async refreshSnapshot(): Promise<void> {
    if (!this.running || this.snapshotController) return;
    const controller = new AbortController();
    this.snapshotController = controller;
    realtimeConnectionState.refreshing = true;
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(SNAPSHOT_TIMEOUT)]);
    try {
      if (await loadRealtimeSnapshot(signal)) {
        signal.throwIfAborted();
        await invalidateReconnectData();
      }
      signal.throwIfAborted();
      realtimeConnectionState.synced();
    } catch (error) {
      if (!controller.signal.aborted) {
        realtimeConnectionState.error =
          error instanceof Error && error.name === "TimeoutError"
            ? "Live data did not respond. Retrying automatically."
            : errorMessage(error, "Could not load live data. Retrying automatically.");
      }
    } finally {
      if (this.snapshotController === controller) {
        this.snapshotController = null;
        realtimeConnectionState.refreshing = false;
      }
    }
  }

  /**
   * Apply an event at once when the page has been still, and otherwise with
   * those that follow it, so a burst is drawn in a few steps. The time is
   * checked on every event too, as a burst or a hidden tab holds timers back.
   */
  private receive(event: LiveEvent): void {
    this.pending.push(event);
    if (performance.now() - this.appliedAt >= APPLY_INTERVAL) this.applyPending();
    else this.applyId ??= setTimeout(() => this.applyPending(), APPLY_INTERVAL);
  }

  /** Apply the events that wait, which the page then draws together. */
  private applyPending(): void {
    const events = this.takePending();
    if (events.length === 0) return;
    this.appliedAt = performance.now();
    try {
      for (const event of events) realtimeStream.applyEvent(event);
    } catch {
      this.rejectUpdate();
    }
  }

  private takePending(): LiveEvent[] {
    if (this.applyId) clearTimeout(this.applyId);
    this.applyId = null;
    const events = this.pending;
    this.pending = [];
    return events;
  }

  /** Start over from a new snapshot after an update that could not be read. */
  private rejectUpdate(): void {
    realtimeConnectionState.error = "Could not read a live update. Reconnecting...";
    this.socket?.close();
  }

  /** Follow the server from the snapshot that starts every connection. */
  private applySnapshot(snapshot: RealtimeSnapshot): void {
    realtimeStream.applySnapshot(snapshot);
    this.reconnectDelay = MIN_RECONNECT_DELAY;
    realtimeConnectionState.connected = true;
    const socket = this.socket;
    void invalidateReconnectData()
      .then(() => {
        if (this.socket === socket) realtimeConnectionState.synced();
      })
      .catch((error: unknown) => {
        if (this.socket === socket) realtimeConnectionState.refreshFailed(error);
      });
  }

  private scheduleReconnect(): void {
    if (this.reconnectId) return;
    this.reconnectId = setTimeout(() => {
      this.reconnectId = null;
      this.connect();
    }, this.reconnectDelay);
    this.reconnectDelay = Math.min(this.reconnectDelay * 2, MAX_RECONNECT_DELAY);
  }

  private stopReconnect(): void {
    if (!this.reconnectId) return;
    clearTimeout(this.reconnectId);
    this.reconnectId = null;
  }

  private startTimeout(): void {
    this.stopTimeout();
    this.timeoutId = setInterval(() => {
      const limit = realtimeConnectionState.connected ? IDLE_TIMEOUT : SNAPSHOT_TIMEOUT;
      if (Date.now() - this.lastMessage > limit) this.socket?.close();
    }, 5000);
  }

  private stopTimeout(): void {
    if (!this.timeoutId) return;
    clearInterval(this.timeoutId);
    this.timeoutId = null;
  }

  private startFallbackLoop(): void {
    if (this.fallbackId) return;
    this.fallbackId = setInterval(() => {
      if (!this.running || (realtimeConnectionState.connected && !realtimeConnectionState.error)) {
        return;
      }
      void this.refreshSnapshot();
    }, FALLBACK_INTERVAL);
  }

  private stopFallbackLoop(): void {
    if (!this.fallbackId) return;
    clearInterval(this.fallbackId);
    this.fallbackId = null;
  }
}

export const realtimeTransport = new RealtimeTransport();
