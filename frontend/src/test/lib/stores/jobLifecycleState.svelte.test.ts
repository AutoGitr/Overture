import { beforeEach, describe, expect, it } from "vitest";
import { JobLifecycleState } from "../../../lib/stores/jobLifecycleState.svelte";
import { serverClock } from "../../../lib/stores/serverClock";
import { logEntry, loggedLines, syncEvent } from "../../helpers/fixtures";

describe("JobLifecycleState", () => {
  let state: JobLifecycleState;
  beforeEach(() => {
    state = new JobLifecycleState();
  });

  it("shows what each event of a run says, up to its ending", () => {
    const added = logEntry("Added", "Alien", "new library item");
    const removed = logEntry("Removed", "Aliens", "no longer on the media server");
    expect(state.hasRun).toBe(false);

    state.apply(syncEvent("started", { read: 7, schedule: "Nightly" }));
    expect([state.running, state.hasRun, state.planning, state.read]).toEqual([
      true,
      true,
      true,
      7,
    ]);
    expect(state.progress).toBe(0);
    expect(state.schedule).toBe("Nightly");

    state.apply(syncEvent("progress", { done: 1, total: 4, log: added }));
    expect([state.planning, state.progress, state.count("Added")]).toEqual([false, 25, 1]);

    state.apply(
      syncEvent("completed", {
        done: 4,
        total: 4,
        log: removed,
        log_outcomes: { Added: 1, Removed: 1 },
        // One line can sum up several targets.
        log_targets: { Added: 1, Removed: 3 },
      }),
    );
    expect([state.status, state.running, state.hasRun]).toEqual(["completed", false, true]);
    expect([state.progress, state.count("Removed"), state.count("Updated")]).toEqual([100, 3, 0]);
    expect([state.started_at, state.finished_at]).toEqual([
      "2026-01-01T00:00:00Z",
      "2026-01-01T00:05:00Z",
    ]);
    expect(loggedLines(state.log)).toEqual([added, removed]);
  });

  it("moves the bar with every item of a long run", () => {
    state.apply(syncEvent("progress", { done: 1, total: 4450 }));
    const first = state.progress;
    state.apply(syncEvent("progress", { done: 2, total: 4450 }));

    expect(first).toBeGreaterThan(0);
    expect(state.progress).toBeGreaterThan(first);
  });

  it("starts over with the next run", () => {
    state.apply(
      syncEvent("failed", {
        job: { kind: "sync", status: "failed", error: { message: "Plex is unreachable" } },
        log: logEntry("Error", "Library sync", "Plex is unreachable"),
      }),
    );
    expect([state.status, state.error]).toEqual(["failed", "Plex is unreachable"]);

    state.apply(syncEvent("started", { run_id: "next" }));

    expect([state.running, state.error, state.finished_at]).toEqual([true, null, null]);
    expect([state.count("Error"), state.log.total]).toEqual([0, 0]);
  });

  it("shows an accepted start as running until the run's first event", () => {
    serverClock.restart("2026-06-02T10:00:00Z");

    state.markStartAccepted();
    expect(state.running).toBe(true);
    expect(state.started_at).toMatch(/^2026-06-02T10:00:0/);

    state.apply(syncEvent("stopped"));
    state.markStartAccepted();
    expect(state.status).toBe("stopped");
  });

  it("shows a running job as stopping until it ends, and an idle one as it is", () => {
    state.markStopRequested();
    expect(state.stopping).toBe(false);

    state.apply(syncEvent("started"));
    state.markStopRequested();
    state.apply(syncEvent("progress"));
    expect(state.stopping).toBe(true);

    state.apply(syncEvent("stopped"));
    expect(state.stopping).toBe(false);
  });

  it("forgets everything a cleared run showed", () => {
    state.apply(syncEvent("completed", { log: logEntry("Added", "Alien", "new") }));

    state.reset();

    expect([state.hasRun, state.finished_at, state.count("Added")]).toEqual([false, null, 0]);
  });
});
