import { settingsState } from "../../../lib/stores/settingsState.svelte";
import { afterEach, describe, expect, it, vi } from "vitest";
import { JobLogFeed } from "../../../lib/stores/jobLogFeed.svelte";
import { JobLifecycleState } from "../../../lib/stores/jobLifecycleState.svelte";
import { jobEvent, logEntry, mediaServers, appSettings } from "../../helpers/fixtures";
import { type FetchCall, mockFetchRoutes } from "../../helpers/fetch";
import type { MediaServerRead } from "../../../generated/rest/types.gen";
import type { JobOutcome } from "../../../generated/ws";

/** A stored log of `total` lines whose targets name their position. */
function storedLog(total: number) {
  return mockFetchRoutes({
    "/api/job-snapshots/log/run": ({ url }: FetchCall) => {
      const params = new URL(url, location.origin).searchParams;
      const offset = Number(params.get("offset"));
      const limit = Number(params.get("limit"));
      const items = Array.from({ length: Math.max(0, Math.min(limit, total - offset)) }, (_, i) =>
        logEntry("Checked", `Line ${offset + i}`, "stored"),
      );
      return Response.json({ run_id: "run", total, offset, items });
    },
  });
}

/** A stored log of *outcomes*, which the server filters by the outcomes asked for. */
function storedOutcomes(outcomes: JobOutcome[]) {
  return mockFetchRoutes({
    "/api/job-snapshots/log/run": ({ url }: FetchCall) => {
      const params = new URL(url, location.origin).searchParams;
      const offset = Number(params.get("offset"));
      const asked = params.getAll("outcome");
      const lines = outcomes
        .map((outcome, ordinal) => logEntry(outcome, `Line ${ordinal}`, "stored"))
        .filter((entry) => asked.length === 0 || asked.includes(entry.outcome));
      return Response.json({
        run_id: "run",
        total: lines.length,
        offset,
        items: lines.slice(offset, offset + 200),
      });
    },
  });
}

const [plex, emby] = mediaServers("plex", "emby");

/** A stored log of `[outcome, server]` lines, which the server filters as asked. */
function storedServers(lines: [JobOutcome, MediaServerRead | null][]) {
  return mockFetchRoutes({
    "/api/job-snapshots/log/run": ({ url }: FetchCall) => {
      const params = new URL(url, location.origin).searchParams;
      const offset = Number(params.get("offset"));
      const asked = params.getAll("outcome");
      const hidden = params.getAll("hide_server");
      const shown = lines
        .map(([outcome, server], ordinal) =>
          logEntry(outcome, `Line ${ordinal}`, "stored", undefined, server),
        )
        .filter(
          (entry) =>
            (asked.length === 0 || asked.includes(entry.outcome)) &&
            (entry.server_id == null || !hidden.includes(String(entry.server_id))),
        );
      return Response.json({
        run_id: "run",
        total: shown.length,
        offset,
        items: shown.slice(offset, offset + 200),
      });
    },
  });
}

describe("JobLogFeed", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("places each live line where the run numbered it", () => {
    const feed = new JobLogFeed();

    feed.apply(jobEvent({ run_id: "run", log_total: 0 }));
    feed.apply(jobEvent({ run_id: "run", log_total: 1, log: logEntry("Added", "Alien", "new") }));
    feed.apply(jobEvent({ run_id: "run", log_total: 5, log: logEntry("Added", "Aliens", "new") }));

    expect(feed.total).toBe(5);
    expect(feed.lines.get(0)?.target).toBe("Alien");
    expect(feed.lines.get(4)?.target).toBe("Aliens");
    expect(feed.lines.has(2)).toBe(false);
  });

  it("starts over when a new run begins", () => {
    const feed = new JobLogFeed();
    feed.apply(jobEvent({ run_id: "old", log_total: 1, log: logEntry("Added", "Alien", "new") }));

    feed.apply(jobEvent({ run_id: "new", log_total: 0 }));

    expect(feed.total).toBe(0);
    expect(feed.lines.size).toBe(0);
  });

  it("numbers the lines of a run that is not stored itself", () => {
    const feed = new JobLogFeed();

    feed.apply(jobEvent({ log: logEntry("Started", "Backup", "running") }));
    feed.apply(jobEvent({ log: logEntry("Added", "Backup", "done") }));

    expect(feed.total).toBe(2);
    expect(feed.lines.get(1)?.reason).toBe("done");
  });

  it("fetches the stored lines that scroll into view", async () => {
    const { calls } = storedLog(500);
    const feed = new JobLogFeed();
    feed.apply(jobEvent({ run_id: "run", log_total: 500 }));

    feed.show(190, 210);

    await vi.waitFor(() => expect(feed.lines.get(209)?.target).toBe("Line 209"));
    expect(calls.map((call) => call.url)).toEqual([
      "/api/job-snapshots/log/run?offset=0&limit=200",
      "/api/job-snapshots/log/run?offset=200&limit=200",
    ]);

    feed.show(195, 205);
    expect(calls).toHaveLength(2);
  });

  it("drops lines far from the view and fetches them again when needed", async () => {
    storedLog(5000);
    const feed = new JobLogFeed();
    feed.apply(jobEvent({ run_id: "run", log_total: 5000 }));
    feed.show(0, 20);
    await vi.waitFor(() => expect(feed.lines.has(0)).toBe(true));

    feed.show(4000, 4020);

    expect(feed.lines.has(0)).toBe(false);
    await vi.waitFor(() => expect(feed.lines.get(4000)?.target).toBe("Line 4000"));
  });

  it("lists only the outcomes shown, by the counts the run's events carry", async () => {
    storedOutcomes(["Added", "Error", "Added", "Unchanged"]);
    const feed = new JobLogFeed();
    // One "Added" line sums up 94 titles: a filter counts its targets, the list its lines.
    feed.apply(
      jobEvent({
        run_id: "run",
        log_total: 4,
        log_outcomes: { Added: 2, Error: 1, Unchanged: 1 },
        log_targets: { Added: 95, Error: 1, Unchanged: 1 },
      }),
    );
    feed.show(0, 4);
    await vi.waitFor(() => expect(feed.lines.size).toBe(4));
    expect(feed.groups.map(({ key, count, shown }) => [key, count, shown])).toEqual([
      ["Added", 95, true],
      ["Unchanged", 1, true],
      ["Error", 1, true],
    ]);

    feed.toggleOutcome("Added");

    expect(feed.groups.find((group) => group.key === "Added")?.shown).toBe(false);
    expect(feed.total).toBe(2);
    await vi.waitFor(() => expect(feed.lines.get(1)?.target).toBe("Line 3"));
    expect(feed.lines.get(0)?.target).toBe("Line 1");

    // A live line joins the filtered list only when its outcome is shown.
    feed.apply(
      jobEvent({
        run_id: "run",
        log_total: 5,
        log_outcomes: { Added: 3, Error: 1, Unchanged: 1 },
        log: logEntry("Added", "Line 4", "live"),
      }),
    );
    feed.apply(
      jobEvent({
        run_id: "run",
        log_total: 6,
        log_outcomes: { Added: 3, Error: 2, Unchanged: 1 },
        log: logEntry("Error", "Line 5", "live"),
      }),
    );
    expect([feed.total, feed.lines.get(2)?.target]).toEqual([3, "Line 5"]);
  });

  it("offers a retry when a page fails to load", async () => {
    mockFetchRoutes({});
    const feed = new JobLogFeed();
    feed.apply(jobEvent({ run_id: "run", log_total: 10 }));

    feed.show(0, 10);
    await vi.waitFor(() => expect(feed.error).not.toBe(""));

    storedLog(10);
    feed.retry();
    await vi.waitFor(() => expect(feed.lines.size).toBe(10));
    expect(feed.error).toBe("");
  });

  it("fills an incomplete visible page when the operation stops without scrolling", async () => {
    const job = new JobLifecycleState({ failureMessage: "Failed" });
    const { calls } = storedLog(0);
    job.handleStarted(jobEvent({ run_id: "run", log_total: 3 }));
    job.log.show(0, 3);
    await vi.waitFor(() => expect(calls).toHaveLength(1));
    storedLog(3);
    job.handleStopped(jobEvent({ run_id: "run", log_total: 3 }));
    await vi.waitFor(() => expect(job.log.lines.size).toBe(3));
    expect(job.log.lines.get(2)?.target).toBe("Line 2");
  });

  it("reconciles log total to the persisted count on completion or stop", async () => {
    const feed = new JobLogFeed();
    // Optimistically had 10 total
    feed.apply(jobEvent({ run_id: "run", log_total: 10 }));
    feed.show(0, 10);
    expect(feed.total).toBe(10);

    // Database actually has 4 entries on stop
    storedLog(4);
    feed.finish(jobEvent({ run_id: "run", log_total: 4 }));
    await vi.waitFor(() => expect(feed.lines.size).toBe(4));
    expect(feed.total).toBe(4);
    expect(feed.lines.has(4)).toBe(false);
  });
  it("offers a filter for the server of a run's first line", () => {
    const job = new JobLifecycleState({ failureMessage: "Failed" });
    job.handleStarted(jobEvent({ run_id: "run", log_total: 0 }));
    job.handleProgress(
      jobEvent({
        run_id: "run",
        log_total: 1,
        log_outcomes: { Started: 1 },
        log_servers: { [plex!.id]: { Started: 1 } },
        log: logEntry("Started", "Sync", "reading libraries from Plex", undefined, plex),
      }),
    );

    expect(job.log.groups.map(({ key }) => key)).toEqual(["Started"]);
    expect(job.log.serverGroups.map(({ key, count }) => [key, count])).toEqual([
      [String(plex!.id), 1],
    ]);
  });

  it("hides a media server's lines and keeps lines about no server", async () => {
    storedServers([
      ["Added", plex!],
      ["Added", emby!],
      ["Error", emby!],
      ["Started", null],
    ]);
    const feed = new JobLogFeed();
    feed.apply(
      jobEvent({
        run_id: "run",
        log_total: 4,
        log_outcomes: { Added: 2, Error: 1, Started: 1 },
        log_servers: { [plex!.id]: { Added: 1 }, [emby!.id]: { Added: 1, Error: 1 } },
      }),
    );
    feed.show(0, 4);
    expect(feed.serverGroups.map(({ key, count }) => [key, count])).toEqual([
      [String(plex!.id), 1],
      [String(emby!.id), 2],
    ]);

    feed.toggleServer(emby!.id);

    expect(feed.total).toBe(2);
    await vi.waitFor(() => expect(feed.lines.get(1)?.target).toBe("Line 3"));
    expect(feed.lines.get(0)?.target).toBe("Line 0");

    // Both filters together count only the lines each leaves.
    feed.toggleOutcome("Started");
    expect(feed.total).toBe(1);
  });

  it("lists its servers in the order they are configured, and none without a run", () => {
    settingsState.load(appSettings({ media_servers: mediaServers("plex", "emby") }));
    const feed = new JobLogFeed();
    expect(feed.serverGroups).toEqual([]);
    expect(feed.groups).toEqual([]);

    feed.apply(
      jobEvent({ run_id: "run", log_total: 3, log_servers: { 2: { Added: 2 }, 1: { Added: 1 } } }),
    );

    expect(feed.serverGroups.map((group) => [group.label, group.count])).toEqual([
      ["Plex", 1],
      ["Emby", 2],
    ]);
  });

  it("takes live lines about the servers still shown", async () => {
    storedServers([["Added", plex!]]);
    const feed = new JobLogFeed();
    feed.apply(
      jobEvent({
        run_id: "run",
        log_total: 1,
        log_outcomes: { Added: 1 },
        log_servers: { 1: { Added: 1 } },
      }),
    );
    feed.toggleServer(1);
    feed.apply(
      jobEvent({
        run_id: "run",
        log_total: 2,
        log_outcomes: { Added: 2 },
        log_servers: { 1: { Added: 1 }, 2: { Added: 1 } },
        log: logEntry("Added", "On Emby", "new", undefined, emby),
      }),
    );
    expect(feed.lines.get(0)?.target).toBe("On Emby");

    feed.toggleServer(1);
    expect(feed.total).toBe(2);
    feed.toggleOutcome("Added");
    feed.toggleOutcome("Added");
    expect(feed.total).toBe(2);
  });

  it("holds a long live run's lines only near those shown", () => {
    const feed = new JobLogFeed();
    for (let line = 1; line <= 3001; line++) {
      feed.apply(jobEvent({ log: logEntry("Added", `Line ${line}`, "new") }));
    }
    expect(feed.total).toBe(3001);
    expect(feed.lines.size).toBe(1000);
  });

  it("ends with the stored counts, dropping lines that were never saved", async () => {
    storedOutcomes(["Added"]);
    const feed = new JobLogFeed();
    for (const log_total of [1, 2]) {
      feed.apply(
        jobEvent({
          run_id: "run",
          log_total,
          log_outcomes: { Added: log_total },
          log: logEntry("Added", `Live ${log_total}`, "new"),
        }),
      );
    }
    const ending = jobEvent({
      run_id: "run",
      log_total: 1,
      log_outcomes: { Added: 1 },
      log_servers: { 1: { Added: 1 } },
    });

    feed.finish(ending);

    expect(feed.total).toBe(1);
    expect([...feed.lines.keys()]).toEqual([0]);

    feed.toggleOutcome("Added");
    feed.finish(ending);
    expect(feed.total).toBe(0);
  });

  it("keeps a line that arrived live over the stored one fetched with it", async () => {
    storedLog(2);
    const feed = new JobLogFeed();
    feed.apply(jobEvent({ run_id: "run", log_total: 1 }));
    feed.show(0, 2);
    feed.apply(jobEvent({ run_id: "run", log_total: 2, log: logEntry("Added", "Live", "new") }));

    await vi.waitFor(() => expect(feed.lines.get(0)?.target).toBe("Line 0"));
    expect(feed.lines.get(1)?.target).toBe("Live");
  });

  it("drops a page whose filters changed while its body arrived", async () => {
    const body = new TransformStream<Uint8Array, Uint8Array>();
    const writer = body.writable.getWriter();
    const fetchMock = vi.fn(
      async () => new Response(body.readable, { headers: { "Content-Type": "application/json" } }),
    );
    vi.stubGlobal("fetch", fetchMock);
    const feed = new JobLogFeed();
    feed.apply(jobEvent({ run_id: "run", log_total: 1 }));
    feed.show(0, 1);
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalled());
    await new Promise((resolve) => {
      setTimeout(resolve, 0);
    });

    feed.reset();
    const page = { run_id: "run", total: 1, offset: 0, items: [logEntry("Added", "Old", "new")] };
    await writer.write(new TextEncoder().encode(JSON.stringify(page)));
    await writer.close();
    await new Promise((resolve) => {
      setTimeout(resolve, 0);
    });

    expect(feed.lines.size).toBe(0);
    expect(feed.error).toBe("");
  });
});
