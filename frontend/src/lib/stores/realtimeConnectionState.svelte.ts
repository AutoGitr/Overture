import { errorMessage } from "../utils/errors";

class RealtimeConnectionState {
  /** Whether the live connection has brought its snapshot, and so follows the server. */
  connected = $state(false);
  error = $state("");
  refreshing = $state(false);
  lastSyncedAt = $state<number | null>(null);

  reset(): void {
    this.connected = false;
    this.error = "";
    this.refreshing = false;
    this.lastSyncedAt = null;
  }

  /** Say that what the page shows could not be read again. */
  refreshFailed(error: unknown): void {
    this.error = errorMessage(error, "Could not refresh live data. Please retry.");
  }

  synced(): void {
    this.lastSyncedAt = Date.now();
    this.error = "";
  }
}

export const realtimeConnectionState = new RealtimeConnectionState();
