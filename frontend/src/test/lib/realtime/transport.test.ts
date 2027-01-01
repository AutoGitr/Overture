import { NamedError } from "../../helpers/errors";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { JobEvent, RealtimeSnapshot } from "../../../generated/rest/types.gen";
import { queryClient } from "../../../lib/rest/queryClient";
import { ApiError, setUnauthorizedHandler } from "../../../lib/rest/transport";
import { realtimeConnectionState } from "../../../lib/stores/realtimeConnectionState.svelte";
import { syncState } from "../../../lib/stores/jobStates.svelte";
import {
  logEntry,
  loggedLines,
  realtimeSnapshot,
  syncEvent,
  wsMessage,
} from "../../helpers/fixtures";
import { FakeWebSocket } from "../../helpers/websocket";

const invalidateReconnectData = vi.hoisted(() => vi.fn(async () => {}));

const bootstrap = vi.hoisted(() => ({
  loadRealtimeSnapshot: vi.fn(async (_signal: AbortSignal) => true),
}));

vi.mock("../../../lib/rest/cache", async (original) => ({
  ...(await original<typeof import("../../../lib/rest/cache")>()),
  invalidateReconnectData,
}));
vi.mock("../../../lib/realtime/bootstrap", () => bootstrap);

const epoch = "epoch-1";

function snapshot(overrides: Partial<RealtimeSnapshot> = {}) {
  const data = realtimeSnapshot(overrides);
  return { epoch: data.epoch, sequence: data.sequence, event: "realtime.snapshot", data };
}

/** The next event of a running sync. */
function progress(sequence: number, overrides: Partial<JobEvent>, currentEpoch = epoch) {
  return wsMessage("job", syncEvent("progress", overrides), sequence, currentEpoch);
}

async function loadTransport() {
  vi.stubGlobal("WebSocket", FakeWebSocket);
  const module = await import("../../../lib/realtime/transport");
  return module.realtimeTransport;
}

describe("realtimeTransport", () => {
  beforeEach(() => {
    FakeWebSocket.reset();
    queryClient.clear();
    invalidateReconnectData.mockClear();
    bootstrap.loadRealtimeSnapshot.mockReset();
    bootstrap.loadRealtimeSnapshot.mockResolvedValue(true);
    invalidateReconnectData.mockResolvedValue(undefined);
    syncState.reset();
  });

  afterEach(async () => {
    const { realtimeTransport } = await import("../../../lib/realtime/transport");
    realtimeTransport.disconnect();
    setUnauthorizedHandler(null);
  });

  it("is connected once the server has sent its snapshot", async () => {
    const transport = await loadTransport();
    transport.connect();
    const socket = FakeWebSocket.instances[0]!;
    expect(socket.url).toBe("ws://localhost:3000/ws");
    expect(realtimeConnectionState.connected).toBe(false);

    socket.receive(snapshot());
    expect(realtimeConnectionState.connected).toBe(true);
  });

  it("uses REST snapshots only while the websocket is unavailable", async () => {
    vi.useFakeTimers();
    const transport = await loadTransport();
    transport.connect();

    expect(bootstrap.loadRealtimeSnapshot).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(5000);
    expect(bootstrap.loadRealtimeSnapshot).toHaveBeenCalledOnce();

    FakeWebSocket.instances[0]!.receive(snapshot());
    bootstrap.loadRealtimeSnapshot.mockClear();
    await vi.advanceTimersByTimeAsync(5000);

    expect(bootstrap.loadRealtimeSnapshot).not.toHaveBeenCalled();
  });

  it("refetches nothing while polled snapshots bring no news", async () => {
    vi.useFakeTimers();
    const transport = await loadTransport();
    transport.connect();
    await vi.advanceTimersByTimeAsync(5000);
    expect(invalidateReconnectData).toHaveBeenCalledOnce();

    bootstrap.loadRealtimeSnapshot.mockResolvedValue(false);
    await vi.advanceTimersByTimeAsync(15_000);

    expect(bootstrap.loadRealtimeSnapshot).toHaveBeenCalledTimes(4);
    expect(invalidateReconnectData).toHaveBeenCalledOnce();
    expect(realtimeConnectionState.error).toBe("");
    transport.disconnect();
  });

  it("exposes snapshot failures and clears them after a successful retry", async () => {
    vi.useFakeTimers();
    bootstrap.loadRealtimeSnapshot.mockRejectedValueOnce(new ApiError("Snapshot unavailable", 503));
    const transport = await loadTransport();
    transport.connect();
    await vi.advanceTimersByTimeAsync(5000);
    expect(realtimeConnectionState.error).toContain("Snapshot unavailable");
    expect(realtimeConnectionState.lastSyncedAt).toBeNull();
    await transport.retry();
    expect(realtimeConnectionState.error).toBe("");
    expect(realtimeConnectionState.lastSyncedAt).not.toBeNull();
  });

  it("does not overlap snapshot requests and cancels them on disconnect", async () => {
    vi.useFakeTimers();
    bootstrap.loadRealtimeSnapshot.mockImplementationOnce(
      async (signal) =>
        new Promise((_, reject) => {
          signal.addEventListener("abort", () => reject(signal.reason as Error), { once: true });
        }),
    );
    const transport = await loadTransport();
    transport.connect();
    await vi.advanceTimersByTimeAsync(10_000);
    expect(bootstrap.loadRealtimeSnapshot).toHaveBeenCalledOnce();
    expect(realtimeConnectionState.refreshing).toBe(true);
    transport.disconnect();
    await vi.advanceTimersByTimeAsync(0);
    expect(bootstrap.loadRealtimeSnapshot.mock.calls[0]?.[0].aborted).toBe(true);
    expect(realtimeConnectionState.error).toBe("");
    expect(realtimeConnectionState.refreshing).toBe(false);
  });

  it("reports authentication rejection once and stops reconnecting", async () => {
    vi.useFakeTimers();
    const expired = vi.fn<() => void>();
    setUnauthorizedHandler(expired);
    const transport = await loadTransport();
    transport.connect();
    FakeWebSocket.instances[0]!.close(4001);
    await vi.advanceTimersByTimeAsync(60_000);
    expect(expired).toHaveBeenCalledOnce();
    expect(FakeWebSocket.instances).toHaveLength(1);
    expect(realtimeConnectionState.connected).toBe(false);
  });

  it("ignores delayed callbacks from a previous connection", async () => {
    vi.useFakeTimers();
    const transport = await loadTransport();
    transport.connect();
    const previous = FakeWebSocket.instances[0]!;
    transport.disconnect();
    transport.connect();
    const current = FakeWebSocket.instances[1]!;
    current.receive(snapshot());
    previous.receive(progress(99, { done: 99, total: 100 }));
    previous.dispatchEvent(new CloseEvent("close", { code: 4001 }));
    await vi.advanceTimersByTimeAsync(0);
    expect(syncState.done).toBe(0);
    expect(realtimeConnectionState.connected).toBe(true);
  });

  it("reconnects once the server has been silent for longer than its heartbeat", async () => {
    vi.useFakeTimers();
    const transport = await loadTransport();
    transport.connect();
    const socket = FakeWebSocket.instances[0]!;
    socket.receive(snapshot());
    await vi.advanceTimersByTimeAsync(30_000);
    socket.receive({ event: "ping" });
    await vi.advanceTimersByTimeAsync(45_000);
    expect(socket.closed).toBe(false);

    await vi.advanceTimersByTimeAsync(5000);
    expect(socket.closed).toBe(true);
  });

  it("reports cache refresh failures after reconnect instead of claiming fresh data", async () => {
    vi.useFakeTimers();
    const transport = await loadTransport();
    transport.connect();
    await vi.advanceTimersByTimeAsync(0);
    invalidateReconnectData.mockRejectedValueOnce(new ApiError("Library unavailable", 503));
    FakeWebSocket.instances[0]!.receive(snapshot());
    await vi.advanceTimersByTimeAsync(0);
    expect(realtimeConnectionState.error).toBe("Library unavailable");
    await transport.retry();
    expect(realtimeConnectionState.error).toBe("");
  });

  it("does not project a delayed snapshot older than the applied watermark", async () => {
    const transport = await loadTransport();
    transport.connect();
    const socket = FakeWebSocket.instances[0]!;
    socket.receive(snapshot());
    socket.receive(
      progress(1, {
        done: 1,
        total: 2,
        log: logEntry("Added", "Fresh", "new"),
      }),
    );

    socket.receive(snapshot());

    expect(syncState.done).toBe(1);
    expect(loggedLines(syncState.log)).toEqual([logEntry("Added", "Fresh", "new")]);
  });

  it("draws a burst in steps, its first event at once and the rest together", async () => {
    vi.useFakeTimers();
    const transport = await loadTransport();
    transport.connect();
    const socket = FakeWebSocket.instances[0]!;
    socket.receive(snapshot());
    await vi.advanceTimersByTimeAsync(1000);
    const apply = vi.spyOn(syncState, "apply");

    for (let done = 1; done <= 50; done++) socket.receive(progress(done, { done, total: 50 }));
    expect(syncState.done).toBe(1);

    await vi.advanceTimersByTimeAsync(100);
    expect(syncState.done).toBe(50);
    expect(apply).toHaveBeenCalledTimes(50);

    // The page has been still since, so the next one does not wait.
    await vi.advanceTimersByTimeAsync(100);
    socket.receive(progress(51, { done: 51, total: 51 }));
    expect(syncState.done).toBe(51);
  });

  it("applies what waits with the next event when its timer is held back", async () => {
    vi.useFakeTimers({ toFake: ["performance", "setTimeout"] });
    const transport = await loadTransport();
    transport.connect();
    const socket = FakeWebSocket.instances[0]!;
    socket.receive(snapshot());
    socket.receive(progress(1, { done: 1, total: 3 }));
    socket.receive(progress(2, { done: 2, total: 3 }));
    expect(syncState.done).toBe(1);

    const now = performance.now();
    vi.spyOn(performance, "now").mockReturnValue(now + 100);
    socket.receive(progress(3, { done: 3, total: 3 }));

    expect(syncState.done).toBe(3);
  });

  it("applies what waits before a snapshot or the end of its connection", async () => {
    vi.useFakeTimers();
    const transport = await loadTransport();
    transport.connect();
    const socket = FakeWebSocket.instances[0]!;
    socket.receive(snapshot());
    const lines = ["First", "Second", "Third"].map((name) => logEntry("Added", name, "new"));
    const event = (sequence: number) =>
      progress(sequence, {
        done: sequence,
        total: 3,
        log: lines[sequence - 1]!,
        log_outcomes: { Added: sequence },
      });
    socket.receive(event(1));
    socket.receive(event(2));

    socket.receive(
      snapshot({
        sequence: 2,
        jobs: [
          syncEvent("progress", { done: 2, total: 3, log: lines[1]!, log_outcomes: { Added: 2 } }),
        ],
      }),
    );
    expect(loggedLines(syncState.log)).toEqual(lines.slice(0, 2));

    socket.receive(event(3));
    socket.close();
    expect(loggedLines(syncState.log)).toEqual(lines);
  });

  it("reconnects for a fresh snapshot when an update cannot be applied", async () => {
    vi.useFakeTimers();
    const transport = await loadTransport();
    transport.connect();
    const socket = FakeWebSocket.instances[0]!;
    socket.receive(snapshot());
    vi.spyOn(syncState, "apply").mockImplementationOnce(() => {
      throw new TypeError("unreadable");
    });

    socket.receive(progress(1, { done: 1, total: 2 }));

    expect(realtimeConnectionState.error).toContain("Could not read a live update");
    await vi.advanceTimersByTimeAsync(1000);
    expect(FakeWebSocket.instances).toHaveLength(2);
  });

  it("ignores malformed envelopes", async () => {
    const transport = await loadTransport();
    transport.connect();
    const socket = FakeWebSocket.instances[0]!;
    socket.receive(snapshot());

    socket.receive({ event: "job", data: syncEvent("progress", { done: 1, total: 2 }) });

    expect(syncState.done).toBe(0);
  });

  it("replaces projected state when the backend epoch changes", async () => {
    vi.useFakeTimers();
    const transport = await loadTransport();
    transport.connect();
    const socket = FakeWebSocket.instances[0]!;
    socket.receive(snapshot());
    socket.receive(progress(1, { done: 1, total: 2, log: logEntry("Added", "Old", "new") }));

    socket.receive(snapshot({ epoch: "epoch-2" }));
    socket.receive(
      progress(1, { done: 2, total: 2, log: logEntry("Added", "New", "new") }, "epoch-2"),
    );
    await vi.advanceTimersByTimeAsync(100);

    expect(syncState.done).toBe(2);
    expect(loggedLines(syncState.log)).toEqual([logEntry("Added", "New", "new")]);
  });

  it("keeps its place in the stream while the connection is down", async () => {
    const transport = await loadTransport();
    const { realtimeStream } = await import("../../../lib/realtime/stream");
    transport.connect();
    const first = FakeWebSocket.instances[0]!;
    first.receive(snapshot());
    first.receive(progress(1, { done: 1, total: 3, log: null }));
    first.close();

    // A snapshot with nothing new then refetches nothing.
    expect(realtimeStream.covers(realtimeSnapshot({ epoch, sequence: 1 }))).toBe(true);
    transport.disconnect();
  });

  it("keeps a running job's log across a brief reconnect", async () => {
    vi.useFakeTimers();
    const transport = await loadTransport();
    transport.connect();
    const first = FakeWebSocket.instances[0]!;
    first.receive(snapshot());
    const running = { done: 1, total: 3, log: logEntry("Added", "First", "new") };
    first.receive(progress(1, running));
    first.close();

    await vi.advanceTimersByTimeAsync(1000);
    const second = FakeWebSocket.instances[1]!;
    second.receive(
      snapshot({
        sequence: 1,
        jobs: [syncEvent("progress", { ...running, log: null })],
      }),
    );
    second.receive(
      progress(2, {
        done: 2,
        total: 3,
        log: logEntry("Added", "Second", "new"),
        log_outcomes: { Added: 2 },
      }),
    );

    expect(loggedLines(syncState.log)).toEqual([
      logEntry("Added", "First", "new"),
      logEntry("Added", "Second", "new"),
    ]);
    transport.disconnect();
  });

  it("retries a connection that never opens while REST fallback remains available", async () => {
    vi.useFakeTimers();
    const transport = await loadTransport();
    transport.connect();
    await vi.advanceTimersByTimeAsync(21_000);
    expect(FakeWebSocket.instances).toHaveLength(2);
    expect(bootstrap.loadRealtimeSnapshot).toHaveBeenCalled();
    transport.disconnect();
  });

  it("refreshes what it shows after a reconnect", async () => {
    vi.useFakeTimers();
    const transport = await loadTransport();
    transport.connect();
    FakeWebSocket.instances[0]!.receive(snapshot());
    invalidateReconnectData.mockClear();
    FakeWebSocket.instances[0]!.close();

    await vi.advanceTimersByTimeAsync(1000);
    FakeWebSocket.instances[1]!.receive(snapshot());

    expect(invalidateReconnectData).toHaveBeenCalledOnce();
  });

  it("waits longer after each failed connection, and starts over once one works", async () => {
    vi.useFakeTimers();
    const transport = await loadTransport();
    transport.connect();
    FakeWebSocket.instances[0]!.close();
    await vi.advanceTimersByTimeAsync(1000);
    FakeWebSocket.instances[1]!.close();
    await vi.advanceTimersByTimeAsync(1000);
    expect(FakeWebSocket.instances).toHaveLength(2);
    await vi.advanceTimersByTimeAsync(1000);
    expect(FakeWebSocket.instances).toHaveLength(3);

    FakeWebSocket.instances[2]!.receive(snapshot());
    FakeWebSocket.instances[2]!.close();
    await vi.advanceTimersByTimeAsync(1000);
    expect(FakeWebSocket.instances).toHaveLength(4);

    transport.disconnect();
    await vi.advanceTimersByTimeAsync(60_000);
    expect(FakeWebSocket.instances).toHaveLength(4);
  });

  it("uses a secure socket on an https page", async () => {
    vi.stubGlobal("location", { protocol: "https:", host: "overture.test" });
    const transport = await loadTransport();
    transport.connect();

    expect(FakeWebSocket.instances[0]?.url).toBe("wss://overture.test/ws");
  });

  it("retries when the browser refuses to create a socket", async () => {
    vi.useFakeTimers();
    const transport = await loadTransport();
    vi.stubGlobal(
      "WebSocket",
      vi.fn(
        class extends EventTarget {
          constructor() {
            super();
            throw new DOMException("Blocked", "SecurityError");
          }
        },
      ),
    );
    transport.connect();
    expect(realtimeConnectionState.connected).toBe(false);

    vi.stubGlobal("WebSocket", FakeWebSocket);
    await vi.advanceTimersByTimeAsync(1000);

    expect(FakeWebSocket.instances).toHaveLength(1);
  });

  it.each([
    ["an unreadable message", (socket: FakeWebSocket) => socket.receive("not json")],
    ["a socket error", (socket: FakeWebSocket) => socket.fail()],
  ])("starts the connection over after %s", async (_case, break_) => {
    vi.useFakeTimers();
    const transport = await loadTransport();
    transport.connect();
    const socket = FakeWebSocket.instances[0]!;
    socket.receive(snapshot());

    break_(socket);
    expect(socket.closed).toBe(true);
    expect(realtimeConnectionState.connected).toBe(false);
    await vi.advanceTimersByTimeAsync(1000);

    expect(FakeWebSocket.instances).toHaveLength(2);
  });

  it("plans one reconnect however often the connection drops before it", async () => {
    vi.useFakeTimers();
    const transport = await loadTransport();
    transport.connect();
    FakeWebSocket.instances[0]!.close();
    transport.connect();
    FakeWebSocket.instances[1]!.close();

    await vi.advanceTimersByTimeAsync(1000);
    expect(FakeWebSocket.instances).toHaveLength(3);
    await vi.advanceTimersByTimeAsync(3000);
    expect(FakeWebSocket.instances).toHaveLength(3);
  });

  it("says live data did not respond when its snapshot times out", async () => {
    vi.useFakeTimers();
    bootstrap.loadRealtimeSnapshot.mockRejectedValueOnce(
      new NamedError("Timed out", "TimeoutError"),
    );
    const transport = await loadTransport();
    transport.connect();
    await vi.advanceTimersByTimeAsync(5000);

    expect(realtimeConnectionState.error).toBe(
      "Live data did not respond. Retrying automatically.",
    );
  });

  it("keeps quiet about a refresh that fails after the connection is gone", async () => {
    vi.useFakeTimers();
    const refresh = Promise.withResolvers<undefined>();
    const transport = await loadTransport();
    transport.connect();
    await vi.advanceTimersByTimeAsync(0);
    invalidateReconnectData.mockReturnValueOnce(refresh.promise);
    FakeWebSocket.instances[0]!.receive(snapshot());
    transport.disconnect();

    refresh.reject(new ApiError("Library unavailable", 503));
    await vi.advanceTimersByTimeAsync(0);

    expect(realtimeConnectionState.error).toBe("");
  });
});
