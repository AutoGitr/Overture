import { render, screen, within } from "@testing-library/svelte";
import { tick } from "svelte";
import { beforeEach, describe, expect, it } from "vitest";
import AssetsResultsView from "../../../../lib/components/operations/AssetsResultsView.svelte";
import { assetsArtState, assetsThemesState } from "../../../../lib/stores/assetsJobState.svelte";
import { downloadState } from "../../../../lib/stores/downloadState.svelte";
import { settingsState } from "../../../../lib/stores/settingsState.svelte";
import {
  appSettings,
  assetsArtEvent,
  assetsThemesEvent,
  itemDownload,
  logEntry,
} from "../../../helpers/fixtures";

function panel(name: string): HTMLElement {
  return screen.getByRole("region", { name });
}

describe("AssetsResultsView", () => {
  beforeEach(() => {
    assetsArtState.reset();
    assetsThemesState.reset();
    settingsState.reset();
    downloadState.replaceSnapshot([]);
  });

  it("shows nothing before either workflow has run", () => {
    render(AssetsResultsView);

    expect(screen.queryByRole("region")).not.toBeInTheDocument();
  });

  it("gives each workflow that ran its own panel and log", () => {
    assetsArtState.apply(assetsArtEvent("started", { run_id: "art" }));
    assetsArtState.apply(
      assetsArtEvent("progress", {
        run_id: "art",
        log: logEntry("Queued", "Alien (poster)", "d=3 from tmdb; 1000x1500"),
      }),
    );

    render(AssetsResultsView);

    expect(within(panel("Art")).getByRole("log")).toHaveTextContent("d=3 from tmdb; 1000x1500");
    expect(screen.queryByRole("region", { name: "Themes" })).not.toBeInTheDocument();
  });

  it("counts only the queued downloads that have not settled", () => {
    assetsThemesState.apply(assetsThemesEvent("started", { total: 3 }));
    assetsThemesState.apply(
      assetsThemesEvent("progress", {
        done: 2,
        settled: 1,
        log_targets: { Queued: 2, Downloaded: 1 },
      }),
    );

    render(AssetsResultsView);

    const themes = panel("Themes");
    expect(within(themes).getByTitle("Downloads waiting or still running")).toHaveTextContent(
      /^queued\s*1$/,
    );
    expect(within(themes).getByTitle("Files downloaded and saved to disk")).toHaveTextContent(
      /^downloaded\s*1$/,
    );
    expect(
      within(themes).getByTitle("Existing file kept and linked to an art URL or YouTube ID"),
    ).toHaveTextContent(/^adopted\s*0$/);
  });

  it("holds a row per lane worker from a run's first download until it ends", async () => {
    settingsState.load(appSettings({ art_download_workers: 2 }));
    assetsArtState.apply(assetsArtEvent("started", { total: 3 }));
    assetsThemesState.apply(assetsThemesEvent("started", { total: 1 }));
    render(AssetsResultsView);
    expect(screen.queryByText("Idle")).not.toBeInTheDocument();

    assetsArtState.apply(
      assetsArtEvent("progress", { done: 3, settled: 0, log_targets: { Queued: 3 } }),
    );
    assetsThemesState.apply(
      assetsThemesEvent("progress", { done: 1, settled: 0, log_targets: { Queued: 1 } }),
    );
    downloadState.handleStarted(itemDownload("art-1", 1, "started"));
    await tick();
    expect(within(panel("Art")).getAllByText("Idle")).toHaveLength(1);
    expect(within(panel("Themes")).getAllByText("Idle")).toHaveLength(1);

    assetsArtState.apply(
      assetsArtEvent("completed", { done: 3, settled: 2, log_targets: { Queued: 3 } }),
    );
    assetsThemesState.apply(
      assetsThemesEvent("completed", { done: 1, settled: 1, log_targets: { Queued: 1 } }),
    );
    await tick();
    expect(screen.queryByText("Idle")).not.toBeInTheDocument();
    expect(within(panel("Art")).getByText("Alien")).toBeInTheDocument();
  });
});
