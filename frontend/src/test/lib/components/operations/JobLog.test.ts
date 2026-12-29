import { fireEvent, render, screen, within } from "@testing-library/svelte";
import { tick } from "svelte";
import { describe, expect, it, vi } from "vitest";
import JobLog from "../../../../lib/components/operations/JobLog.svelte";
import { JobLogFeed } from "../../../../lib/stores/jobLogFeed.svelte";
import { settingsState } from "../../../../lib/stores/settingsState.svelte";
import { appSettings, syncEvent, logEntry, mediaServers } from "../../../helpers/fixtures";

describe("JobLog", () => {
  it("shows each entry's time, outcome, target and reason apart", async () => {
    const entry = logEntry("Error", "Alien (poster)", "lookup failed");
    const feed = new JobLogFeed();
    feed.apply(syncEvent("progress", { log: entry }));

    render(JobLog, { feed });
    await tick();

    const outcome = within(screen.getByRole("log")).getByText("Error");
    expect(outcome).toHaveAttribute("data-tone", "danger");
    expect(screen.getByText("Alien (poster)")).toHaveClass("log-target");
    expect(screen.getByText("lookup failed")).toHaveClass("log-reason");
    const row = outcome.closest(".job-log-row");
    expect(row).toHaveAttribute("title", "Alien (poster) - lookup failed");
    expect(row?.querySelector("time")).toHaveAttribute("datetime", entry.at);
  });

  it("says so before anything is logged", () => {
    render(JobLog, { feed: new JobLogFeed() });

    expect(screen.getByRole("log")).toHaveTextContent("Nothing logged yet");
  });

  it("offers a retry over the lines when a page fails to load", async () => {
    const feed = new JobLogFeed();
    feed.apply(syncEvent("progress", { log: logEntry("Added", "Alien", "new") }));
    feed.error = "Could not load the log. Please retry.";
    const retry = vi.spyOn(feed, "retry");

    render(JobLog, { feed });

    expect(screen.getByRole("alert")).toHaveTextContent("Could not load the log. Please retry.");
    expect(screen.getByText("Alien")).toBeInTheDocument();
    await fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(retry).toHaveBeenCalledOnce();
  });

  it("fills two rows of its panel, filtering by server only across several", async () => {
    const feed = new JobLogFeed();
    const event = syncEvent("progress", {
      log_outcomes: { Added: 2, Started: 1 },
      log_servers: { "1": { Added: 1 } },
    });
    feed.apply(event);

    const { container } = render(JobLog, { feed });
    await tick();

    // JobPanel spans a fixed number of grid rows, two of them this log's.
    expect(container.children).toHaveLength(2);
    expect(screen.getByRole("group", { name: "Show log lines by outcome" })).toBeInTheDocument();
    expect(screen.queryByRole("group", { name: "Show log lines by media server" })).toBeNull();

    feed.apply(
      syncEvent("progress", { ...event, log_servers: { "1": { Added: 1 }, "2": { Added: 1 } } }),
    );
    await tick();

    expect(container.children).toHaveLength(2);
    expect(
      screen.getByRole("group", { name: "Show log lines by media server" }),
    ).toBeInTheDocument();
  });

  it("names each line's server, and filters by outcome and server", async () => {
    settingsState.load(appSettings({ media_servers: mediaServers("plex", "jellyfin") }));
    const feed = new JobLogFeed();
    feed.apply(
      syncEvent("progress", {
        log: logEntry("Added", "Alien", "new", undefined, settingsState.servers[0]),
        log_outcomes: { Added: 1, Started: 1 },
        log_servers: { "1": { Added: 1 }, "2": { Started: 1 } },
      }),
    );
    const outcome = vi.spyOn(feed, "toggleOutcome").mockReturnValue(undefined);
    const server = vi.spyOn(feed, "toggleServer").mockReturnValue(undefined);
    render(JobLog, { feed });
    await tick();

    expect(screen.getByText("Alien").closest(".job-log-row")).toHaveAttribute(
      "title",
      "Plex: Alien - new",
    );
    await fireEvent.click(screen.getByRole("button", { name: /^Added/ }));
    await fireEvent.click(screen.getByRole("button", { name: /^Jellyfin/ }));
    expect(outcome).toHaveBeenCalledWith("Added");
    expect(server).toHaveBeenCalledWith(2);
  });

  it("says when the filters hide every line", async () => {
    const feed = new JobLogFeed();
    feed.apply(syncEvent("progress", { log: logEntry("Added", "Alien", "new") }));
    feed.toggleOutcome("Added");
    render(JobLog, { feed });

    expect(screen.getByRole("log")).toHaveTextContent("No lines match the filters above");
  });
});
