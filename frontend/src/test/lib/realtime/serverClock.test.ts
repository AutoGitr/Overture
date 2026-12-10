import { afterEach, describe, expect, it, vi } from "vitest";
import { serverClock } from "../../../lib/realtime/serverClock";

describe("serverClock", () => {
  afterEach(() => {
    serverClock.restart(new Date().toISOString());
  });

  it("reports the server's time when the browser clock is ahead", () => {
    vi.useFakeTimers({ now: Date.parse("2026-06-02T10:00:04Z"), toFake: ["Date", "performance"] });

    serverClock.restart("2026-06-02T10:00:00Z");
    vi.advanceTimersByTime(2000);

    expect(serverClock.isoNow()).toBe("2026-06-02T10:00:02.000Z");
  });

  it("ignores an unreadable server time", () => {
    vi.useFakeTimers({ now: Date.parse("2026-06-02T10:00:00Z"), toFake: ["Date", "performance"] });

    serverClock.restart("2026-06-02T09:00:00Z");
    serverClock.restart("invalid");
    serverClock.observe("invalid");

    expect(serverClock.now).toBe(Date.parse("2026-06-02T09:00:00Z"));
  });

  it("keeps elapsed time steady when the browser wall clock changes", () => {
    vi.useFakeTimers({ now: Date.parse("2026-06-02T10:00:00Z"), toFake: ["Date", "performance"] });
    serverClock.restart("2026-06-02T10:00:00Z");
    vi.advanceTimersByTime(2000);
    vi.setSystemTime("2026-06-02T10:05:00Z");
    expect(serverClock.isoNow()).toBe("2026-06-02T10:00:02.000Z");
    vi.advanceTimersByTime(1000);
    expect(serverClock.isoNow()).toBe("2026-06-02T10:00:03.000Z");
  });

  it("never runs back for a timestamp that arrived late", () => {
    vi.useFakeTimers({ now: Date.parse("2026-06-02T10:00:00Z"), toFake: ["Date", "performance"] });
    serverClock.restart("2026-06-02T10:00:00Z");
    vi.advanceTimersByTime(6000);

    // Taken at 10:00:01, read five seconds later behind a busy queue.
    serverClock.observe("2026-06-02T10:00:01Z");

    expect(serverClock.isoNow()).toBe("2026-06-02T10:00:06.000Z");
  });

  it("catches up with a timestamp that says the server is ahead", () => {
    vi.useFakeTimers({ now: Date.parse("2026-06-02T10:00:00Z"), toFake: ["Date", "performance"] });
    serverClock.restart("2026-06-02T10:00:00Z");
    vi.advanceTimersByTime(1000);

    serverClock.observe("2026-06-02T10:00:03Z");

    expect(serverClock.isoNow()).toBe("2026-06-02T10:00:03.000Z");
  });

  it("follows a restarted server back", () => {
    vi.useFakeTimers({ now: Date.parse("2026-06-02T10:00:00Z"), toFake: ["Date", "performance"] });
    serverClock.restart("2026-06-02T10:00:00Z");

    serverClock.restart("2026-06-02T09:00:00Z");

    expect(serverClock.isoNow()).toBe("2026-06-02T09:00:00.000Z");
  });
});
