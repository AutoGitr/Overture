import { fireEvent, screen, waitFor, within } from "@testing-library/svelte";
import { beforeEach, describe, expect, it, vi } from "vitest";
import OperationsPopup from "../../../../lib/popups/OperationsPopup.svelte";
import { queryClient } from "../../../../lib/rest/queryClient";
import { ApiError } from "../../../../lib/rest/transport";
import { syncState } from "../../../../lib/stores/jobStates.svelte";
import { assetsArtState, assetsThemesState } from "../../../../lib/stores/assetsJobState.svelte";
import { downloadState } from "../../../../lib/stores/downloadState.svelte";
import { settingsState } from "../../../../lib/stores/settingsState.svelte";
import { uiState } from "../../../../lib/stores/uiState.svelte";
import { renderWithQueryClient, retryEach } from "../../../helpers/render";
import { answerConfirmation } from "../../../helpers/notifications";
import { PERFECT_MATCH_ONLY } from "../../../../generated/settings";
import {
  appSettings,
  assetsArtEvent,
  assetsSchedule,
  assetsThemesEvent,
  mediaServers,
  syncEvent,
} from "../../../helpers/fixtures";
import { showInSidebar } from "../../../helpers/sidebar";

const startAssets = vi.hoisted(() => vi.fn());
const stopAssets = vi.hoisted(() => vi.fn());
const createAssetsSchedule = vi.hoisted(() => vi.fn());
const updateAssetsSchedule = vi.hoisted(() => vi.fn());
const deleteAssetsSchedule = vi.hoisted(() => vi.fn());
const runAssetsSchedule = vi.hoisted(() => vi.fn());

const SAVED_SCHEDULE = assetsSchedule();

const schedules = vi.hoisted(() => ({ value: [] as unknown[] }));

const reads = vi.hoisted(() => ({
  listAssetsSchedules: vi.fn(async () => schedules.value),
  getLibraries: vi.fn(async (options: { query?: { media_type?: string } }) =>
    options.query?.media_type === "movie"
      ? [{ id: "1", title: "Movies", media_type: "movie", server_id: 1, count: 1 }]
      : [],
  ),
  getCatalogStatus: vi.fn(async () => ({ enabled: true })),
  clearJobSnapshot: vi.fn(async () => ({ status: "cleared" })),
  listCollectionGroups: vi.fn(async () => [{ name: "Sagas", set: null }]),
}));

vi.mock("../../../../generated/rest/sdk.gen", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../../generated/rest/sdk.gen")>()),
  ...reads,
}));

vi.mock("../../../../generated/rest/@tanstack/svelte-query.gen", async (importOriginal) => {
  const original =
    await importOriginal<typeof import("../../../../generated/rest/@tanstack/svelte-query.gen")>();
  return {
    ...original,
    createAssetsScheduleMutation: () => ({
      mutationFn: ({ body }: { body: unknown }) => createAssetsSchedule(body),
    }),
    deleteAssetsScheduleMutation: () => ({
      mutationFn: ({ path }: { path: { schedule_id: number } }) =>
        deleteAssetsSchedule(path.schedule_id),
    }),
    runAssetsScheduleMutation: () => ({
      mutationFn: ({ path }: { path: { schedule_id: number } }) =>
        runAssetsSchedule(path.schedule_id),
    }),
    startAssetsMutation: () => ({
      mutationFn: ({ body }: { body: unknown }) => startAssets(body),
    }),
    stopAssetsMutation: () => ({
      mutationFn: (variables?: { body?: unknown }) => stopAssets(variables),
    }),
    updateAssetsScheduleMutation: () => ({
      mutationFn: ({ body, path }: { body: unknown; path: { schedule_id: number } }) =>
        updateAssetsSchedule(path.schedule_id, body),
    }),
  };
});

/** The visible operations panel; the other tabs stay mounted but hidden. */
function assetsPanel() {
  return within(screen.getByRole("tabpanel"));
}

describe("AssetsPopup", () => {
  beforeEach(() => {
    queryClient.clear();
    localStorage.clear();
    showInSidebar({ current: null });
    uiState.openOperations("assets");
    assetsArtState.reset();
    assetsThemesState.reset();
    syncState.reset();
    downloadState.replaceSnapshot([]);
    startAssets.mockResolvedValue({ art: "started", themes: "started" });
    stopAssets.mockResolvedValue({ status: "stopping" });
    createAssetsSchedule.mockResolvedValue({});
    updateAssetsSchedule.mockResolvedValue({});
    deleteAssetsSchedule.mockResolvedValue({ status: "deleted" });
    runAssetsSchedule.mockResolvedValue({ status: "queued" });
    schedules.value = [];
    settingsState.load(appSettings());
  });

  it("runs art and themes over chosen collection groups", async () => {
    settingsState.load(
      appSettings({ media_servers: mediaServers("plex"), collections_supported: true }),
    );
    renderWithQueryClient(OperationsPopup);
    await fireEvent.click(await assetsPanel().findByRole("checkbox", { name: "Sagas" }));
    await fireEvent.click(screen.getByRole("checkbox", { name: "Poster" }));
    await fireEvent.click(screen.getByRole("button", { name: "Run now" }));

    await waitFor(() =>
      expect(startAssets).toHaveBeenCalledWith(
        expect.objectContaining({
          library_ids: [],
          collection_groups: ["Sagas"],
          art: expect.objectContaining({ art_types: ["poster"] }),
        }),
      ),
    );
  });

  it("describes a collections-only schedule without claiming every library", async () => {
    settingsState.load(
      appSettings({ media_servers: mediaServers("plex"), collections_supported: true }),
    );
    schedules.value = [
      assetsSchedule({
        config: { ...SAVED_SCHEDULE.config, library_ids: [], all_collections: true },
      }),
    ];
    renderWithQueryClient(OperationsPopup);
    await fireEvent.click(
      await assetsPanel().findByRole("button", { name: / · Next: /, expanded: false }),
    );

    expect(assetsPanel().getByText("Collections: All collections")).toBeInTheDocument();
    expect(assetsPanel().queryByText(/Libraries:/)).not.toBeInTheDocument();
  });

  it("shows independent downloads alongside the Assets configuration", () => {
    downloadState.trackQueuedCollectionJob({
      jobId: "independent-collection",
      collectionId: 1,
      title: "Movies collection",
    });
    renderWithQueryClient(OperationsPopup);

    expect(assetsPanel().getByRole("region", { name: "Theme downloads" })).toHaveTextContent(
      "Movies collection",
    );
    expect(screen.getByRole("button", { name: "Run now" })).toBeInTheDocument();
    expect(
      screen.getByRole("tab", { name: /Assets/i }).querySelector(".tab-badge"),
    ).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Stop" })).not.toBeInTheDocument();
    expect(stopAssets).not.toHaveBeenCalled();
  });

  it("runs the complete current sidebar snapshot instead of persisted libraries", async () => {
    localStorage.setItem("assetsPopup_selectedLibraries", JSON.stringify(["1"]));
    showInSidebar({ current: { type: "movie", itemIds: [7, 12, 25] } });
    renderWithQueryClient(OperationsPopup);
    await screen.findByRole("checkbox", { name: /Movies/ });
    await fireEvent.click(screen.getByRole("checkbox", { name: /Current sidebar items/ }));
    expect(assetsPanel().getByText("3 movies")).toBeInTheDocument();
    expect(screen.getByRole("checkbox", { name: /Movies/ })).not.toBeChecked();
    expect(screen.getByRole("checkbox", { name: "Season poster" })).toBeDisabled();
    await fireEvent.click(screen.getByRole("checkbox", { name: "Poster" }));
    expect(screen.queryByPlaceholderText("Nightly assets")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save schedule" })).toBeDisabled();
    await fireEvent.click(screen.getByRole("button", { name: "Run now" }));
    await waitFor(() =>
      expect(startAssets).toHaveBeenCalledWith(
        expect.objectContaining({
          library_ids: [],
          item_ids: [7, 12, 25],
          include_unmonitored: false,
        }),
      ),
    );
    showInSidebar({ current: { type: "movie", itemIds: [99] } });
    expect(startAssets.mock.calls[0]?.[0].item_ids).toEqual([7, 12, 25]);
  });

  it("remembers sidebar scope after reopening and clearing results, using fresh item IDs", async () => {
    startAssets.mockResolvedValue({ art: "not_requested", themes: "started" });
    localStorage.setItem("assetsPopup_selectedLibraries", JSON.stringify(["1"]));
    showInSidebar({ current: { type: "movie", itemIds: [7, 12] } });
    const popup = renderWithQueryClient(OperationsPopup);
    await screen.findByRole("checkbox", { name: /Movies/ });
    await fireEvent.click(screen.getByRole("checkbox", { name: /Current sidebar items/ }));
    await fireEvent.click(
      within(screen.getByRole("region", { name: "Art" })).getByRole("checkbox", {
        name: "Enabled",
      }),
    );
    await fireEvent.click(screen.getByRole("button", { name: "Run now" }));
    await waitFor(() => expect(assetsThemesState.running).toBe(true));
    assetsThemesState.apply(
      assetsThemesEvent("completed", { total: 2, done: 2, finished_at: "2026-09-09T12:00:00Z" }),
    );
    popup.unmount();

    showInSidebar({ current: { type: "movie", itemIds: [25] } });
    renderWithQueryClient(OperationsPopup);
    await fireEvent.click(await screen.findByRole("button", { name: "Clear results" }));
    const sidebarCheckbox = await screen.findByRole("checkbox", { name: /Current sidebar items/ });
    expect(sidebarCheckbox).toBeChecked();
    expect(sidebarCheckbox).toHaveAccessibleName("Current sidebar items 1 movie");
    expect(screen.getByRole("checkbox", { name: /Movies/ })).not.toBeChecked();
    await fireEvent.click(screen.getByRole("button", { name: "Run now" }));
    await waitFor(() =>
      expect(startAssets).toHaveBeenLastCalledWith(
        expect.objectContaining({ library_ids: [], item_ids: [25] }),
      ),
    );
  });

  it("supports show artwork and switches back to a clicked library", async () => {
    localStorage.setItem("assetsPopup_selectedLibraries", JSON.stringify(["1"]));
    showInSidebar({ current: { type: "show", itemIds: [8] } });
    renderWithQueryClient(OperationsPopup);
    await screen.findByRole("checkbox", { name: /Movies/ });
    await fireEvent.click(screen.getByRole("checkbox", { name: /Current sidebar items/ }));
    expect(assetsPanel().getByText("1 show")).toBeInTheDocument();
    await fireEvent.click(screen.getByRole("checkbox", { name: "Season poster" }));
    expect(screen.getByRole("checkbox", { name: "Season poster" })).toBeChecked();
    await fireEvent.click(screen.getByRole("checkbox", { name: /Movies/ }));
    expect(screen.getByRole("checkbox", { name: /Movies/ })).toBeChecked();
    expect(screen.getByRole("checkbox", { name: /Current sidebar items/ })).not.toBeChecked();
    expect(screen.getByRole("checkbox", { name: "Season poster" })).not.toBeChecked();
    expect(screen.getByRole("checkbox", { name: "Season poster" })).toBeDisabled();
    await fireEvent.click(screen.getByRole("checkbox", { name: "Poster" }));
    await fireEvent.click(screen.getByRole("button", { name: "Run now" }));
    await waitFor(() =>
      expect(startAssets).toHaveBeenCalledWith(expect.objectContaining({ library_ids: ["1"] })),
    );
    expect(startAssets.mock.calls[0]?.[0]).not.toHaveProperty("item_ids");
    expect(localStorage.getItem("assetsPopup_useSidebarItems")).toBe("false");
  });

  it("prevents empty or unavailable sidebar results from running", async () => {
    showInSidebar({ current: { type: "movie", itemIds: [7] } });
    renderWithQueryClient(OperationsPopup);
    await screen.findByRole("checkbox", { name: /Movies/ });
    await fireEvent.click(screen.getByRole("checkbox", { name: /Current sidebar items/ }));
    await fireEvent.click(
      within(screen.getByRole("region", { name: "Art" })).getByRole("checkbox", {
        name: "Enabled",
      }),
    );
    expect(screen.getByRole("button", { name: "Run now" })).toBeEnabled();
    showInSidebar({ current: { type: "movie", itemIds: [] } });
    await waitFor(() => expect(screen.getByRole("button", { name: "Run now" })).toBeDisabled());
    expect(assetsPanel().getByText("0 movies")).toBeInTheDocument();
    showInSidebar({ current: null });
    await waitFor(() => expect(assetsPanel().queryByText("0 movies")).not.toBeInTheDocument());
    expect(screen.getByRole("button", { name: "Run now" })).toBeDisabled();
    expect(startAssets).not.toHaveBeenCalled();
  });

  it("shows a failed stop request while retaining the running job for retry", async () => {
    assetsArtState.apply(assetsArtEvent("started"));
    stopAssets.mockRejectedValueOnce(new ApiError("Stop unavailable", 503));
    renderWithQueryClient(OperationsPopup);
    await fireEvent.click(await screen.findByRole("button", { name: "Stop" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Stop unavailable");
    expect(assetsArtState.running).toBe(true);
    await fireEvent.click(screen.getByRole("button", { name: "Stop" }));
    await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument());
    expect(stopAssets).toHaveBeenCalledTimes(2);
  });

  it("starts selected art and theme workflows with shared skip settings", async () => {
    renderWithQueryClient(OperationsPopup);

    await screen.findByRole("checkbox", { name: /Movies/ });
    await fireEvent.click(screen.getByRole("checkbox", { name: "Select all libraries" }));
    await fireEvent.click(screen.getByRole("checkbox", { name: "Poster" }));

    const skipInput = screen.getByRole("spinbutton");
    // The server takes whole days only.
    await fireEvent.input(skipInput, { target: { value: "2.5" } });
    await fireEvent.click(screen.getByRole("combobox", { name: "Skip window unit" }));
    await fireEvent.click(screen.getByRole("option", { name: "days" }));
    await fireEvent.click(screen.getByText("Run now"));

    await waitFor(() => {
      expect(startAssets).toHaveBeenCalledWith(
        expect.objectContaining({
          library_ids: ["1"],
          skip_recent_val: 2,
          skip_recent_unit: "days",
          include_unmonitored: false,
          art: expect.objectContaining({
            art_types: ["poster"],
            source_order: ["current_selection", "overturedb", "local_art_matching"],
          }),
          themes: expect.objectContaining({
            source_order: ["current_selection", "overturedb", "themerrdb", "youtube_search"],
          }),
        }),
      );
    });
  });

  it("uses current assetsPopup settings for the unified assets request", async () => {
    localStorage.setItem("assetsPopup_artTypes", JSON.stringify(["poster"]));
    localStorage.setItem("assetsPopup_selectedLibraries", JSON.stringify(["1"]));
    localStorage.setItem("assetsPopup_selectedArtSources", JSON.stringify(["local_art_matching"]));
    // Stored before Current selection existed: it leads the order.
    localStorage.setItem(
      "assetsPopup_artSourceOrder",
      JSON.stringify(["local_art_matching", "overturedb"]),
    );
    localStorage.setItem("assetsPopup_threshold", "7");

    renderWithQueryClient(OperationsPopup);

    await screen.findByRole("checkbox", { name: /Movies/ });
    await fireEvent.click(screen.getByText("Run now"));

    await waitFor(() => {
      expect(startAssets).toHaveBeenCalledWith(
        expect.objectContaining({
          library_ids: ["1"],
          art: expect.objectContaining({
            art_types: ["poster"],
            source_order: ["current_selection", "local_art_matching"],
            threshold: 7,
          }),
          themes: expect.objectContaining({
            source_order: ["current_selection", "overturedb", "themerrdb", "youtube_search"],
          }),
        }),
      );
    });
  });

  it("stops only the running asset workflow", async () => {
    assetsArtState.apply(assetsArtEvent("started", { total: 1 }));
    renderWithQueryClient(OperationsPopup);

    await screen.findByText("Running");
    await fireEvent.click(screen.getByText("Stop"));

    await waitFor(() => {
      expect(stopAssets).toHaveBeenCalledWith({
        body: { art: true, themes: false },
      });
    });
  });

  it("saves the current configuration as a named schedule", async () => {
    renderWithQueryClient(OperationsPopup);

    await screen.findByRole("checkbox", { name: /Movies/ });
    await fireEvent.click(screen.getByRole("checkbox", { name: "Select all libraries" }));
    await fireEvent.click(screen.getByRole("checkbox", { name: "Poster" }));
    await fireEvent.input(screen.getByPlaceholderText("Nightly assets"), {
      target: { value: "Nightly" },
    });
    await fireEvent.click(screen.getByRole("checkbox", { name: "Include unmonitored items" }));
    await fireEvent.input(assetsPanel().getByPlaceholderText("0 3 * * *"), {
      target: { value: "0 5 * * *" },
    });

    await fireEvent.click(screen.getByText("Save schedule"));

    await waitFor(() => {
      expect(createAssetsSchedule).toHaveBeenCalledWith(
        expect.objectContaining({
          name: "Nightly",
          enabled: true,
          cron_expression: "0 5 * * *",
          config: expect.objectContaining({
            library_ids: ["1"],
            include_unmonitored: true,
          }),
        }),
      );
    });
  });

  it("keeps the save button disabled until the schedule is runnable", async () => {
    renderWithQueryClient(OperationsPopup);
    await screen.findByRole("checkbox", { name: /Movies/ });

    const save = screen.getByText("Save schedule");
    expect(save).toBeDisabled();

    await fireEvent.click(screen.getByRole("checkbox", { name: "Select all libraries" }));
    await fireEvent.click(screen.getByRole("checkbox", { name: "Poster" }));
    expect(save).toBeDisabled();

    await fireEvent.input(screen.getByPlaceholderText("Nightly assets"), {
      target: { value: "Nightly" },
    });
    await waitFor(() => expect(save).toBeEnabled());
  });

  it("loads a saved schedule back into the configuration form", async () => {
    schedules.value = [SAVED_SCHEDULE];
    renderWithQueryClient(OperationsPopup);

    await fireEvent.click(await screen.findByLabelText("Edit schedule"));

    await waitFor(() => {
      expect(screen.getByPlaceholderText("Nightly assets")).toHaveValue("Nightly");
      expect(assetsPanel().getByPlaceholderText("0 3 * * *")).toHaveValue("0 4 * * *");
      expect(screen.getByRole("spinbutton")).toHaveValue(4);
    });
    // The saved config disabled themes, so its card is gone from the form.
    expect(screen.queryByText(/Theme search query/)).not.toBeInTheDocument();
    expect(screen.getByText("Update schedule")).toBeInTheDocument();
    expect(screen.getByRole("checkbox", { name: "Include unmonitored items" })).toBeChecked();
    // OvertureDB ranks above Current selection, so it may replace what slots hold.
    expect(screen.getByText(/Art sources:\s*OvertureDB, Current selection/)).toBeInTheDocument();
    await fireEvent.click(screen.getByText("Update schedule"));
    await waitFor(() =>
      expect(updateAssetsSchedule).toHaveBeenCalledWith(
        5,
        expect.objectContaining({
          config: expect.objectContaining({
            include_unmonitored: true,
            art: expect.objectContaining({
              source_order: ["overturedb", "current_selection"],
            }),
          }),
        }),
      ),
    );
  });

  it("persists overrides and sends them with a sidebar run", async () => {
    showInSidebar({ current: { type: "movie", itemIds: [7] } });
    const popup = renderWithQueryClient(OperationsPopup);
    await screen.findByRole("checkbox", { name: /Movies/ });
    await fireEvent.click(screen.getByRole("checkbox", { name: /Current sidebar items/ }));
    await fireEvent.click(
      within(screen.getByRole("region", { name: "Art" })).getByRole("checkbox", {
        name: "Enabled",
      }),
    );
    await fireEvent.click(screen.getByRole("checkbox", { name: "Include unmonitored items" }));
    await waitFor(() =>
      expect(localStorage.getItem("assetsPopup_includeUnmonitored")).toBe("true"),
    );
    popup.unmount();
    renderWithQueryClient(OperationsPopup);
    expect(
      await screen.findByRole("checkbox", { name: "Include unmonitored items" }),
    ).toBeChecked();
    await waitFor(() => expect(screen.getByRole("button", { name: "Run now" })).toBeEnabled());
    await fireEvent.click(screen.getByRole("button", { name: "Run now" }));
    await waitFor(() =>
      expect(startAssets).toHaveBeenCalledWith(
        expect.objectContaining({
          item_ids: [7],
          include_unmonitored: true,
        }),
      ),
    );
  });

  it("runs a saved schedule on demand", async () => {
    schedules.value = [SAVED_SCHEDULE];
    renderWithQueryClient(OperationsPopup);

    await fireEvent.click(await screen.findByLabelText("Run schedule"));

    await waitFor(() => expect(runAssetsSchedule).toHaveBeenCalledWith(5));
  });

  it("preserves settings when library loading fails and supports retry", async () => {
    localStorage.setItem("assetsPopup_selectedLibraries", '["1"]');
    localStorage.setItem("assetsPopup_artTypes", '["poster"]');
    reads.getLibraries.mockRejectedValueOnce(new Error("Libraries unavailable"));
    renderWithQueryClient(OperationsPopup);
    expect(await screen.findByRole("alert")).toHaveTextContent("Libraries unavailable");
    expect(screen.getByRole("button", { name: "Run now" })).toBeDisabled();
    expect(localStorage.getItem("assetsPopup_selectedLibraries")).toBe('["1"]');
    expect(localStorage.getItem("assetsPopup_artTypes")).toBe('["poster"]');
    await fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByRole("checkbox", { name: /Movies/ })).toBeChecked();
    expect(screen.getByRole("button", { name: "Run now" })).toBeEnabled();
  });

  it("preserves preferred sources while catalog status is unavailable", async () => {
    localStorage.setItem("assetsPopup_selectedArtSources", '["overturedb"]');
    reads.getCatalogStatus.mockRejectedValueOnce(new Error("Catalog unavailable"));
    renderWithQueryClient(OperationsPopup);
    await assetsPanel().findByText("Catalog unavailable");
    await screen.findByRole("checkbox", { name: /Movies/ });
    // OvertureDB stays chosen; Current selection always is.
    expect(localStorage.getItem("assetsPopup_selectedArtSources")).toBe(
      '["current_selection","overturedb"]',
    );
  });

  it("shows the stop button immediately upon starting without getting stuck on starting", async () => {
    localStorage.setItem("assetsPopup_selectedLibraries", '["1"]');
    localStorage.setItem("assetsPopup_artTypes", '["poster"]');
    renderWithQueryClient(OperationsPopup);

    await screen.findByRole("checkbox", { name: /Movies/ });
    const runButton = screen.getByRole("button", { name: "Run now" });
    await fireEvent.click(runButton);

    await waitFor(() => expect(startAssets).toHaveBeenCalled());
    const stopButton = await screen.findByRole("button", { name: "Stop" });
    expect(stopButton).toBeInTheDocument();
    expect(stopButton).toBeEnabled();
    expect(screen.queryByRole("button", { name: "Starting..." })).not.toBeInTheDocument();
  });

  it("keeps the form in place when the server refuses a run, without flashing results", async () => {
    localStorage.setItem("assetsPopup_selectedLibraries", '["1"]');
    localStorage.setItem("assetsPopup_artTypes", '["poster"]');
    startAssets.mockRejectedValueOnce(new ApiError("Wait for full sync to finish", 409));
    renderWithQueryClient(OperationsPopup);
    const library = await screen.findByRole("checkbox", { name: /Movies/ });
    const body = document.querySelector(".popup-body")!;

    // Record every frame-visible change the start attempt makes to the popup.
    const changes: string[] = [];
    const observer = new MutationObserver((records) => {
      for (const record of records) {
        if (record.type === "attributes" && body.classList.contains("fill")) changes.push("fill");
        for (const node of record.removedNodes) if (node.contains(library)) changes.push("form");
        for (const node of record.addedNodes) {
          if (/Starting|Stop|Clear results/.test(node.textContent ?? "")) changes.push("results");
        }
      }
    });
    observer.observe(body.closest("dialog") as HTMLElement, {
      subtree: true,
      childList: true,
      attributes: true,
      attributeFilter: ["class"],
    });

    await fireEvent.click(screen.getByRole("button", { name: "Run now" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Wait for full sync to finish");
    observer.disconnect();

    expect(changes).toEqual([]);
    expect(library).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Run now" })).toBeEnabled();
  });

  it("holds Run now while a full sync runs and says why", async () => {
    localStorage.setItem("assetsPopup_selectedLibraries", '["1"]');
    localStorage.setItem("assetsPopup_artTypes", '["poster"]');
    syncState.markStartAccepted();
    renderWithQueryClient(OperationsPopup);
    await screen.findByRole("checkbox", { name: /Movies/ });

    expect(screen.getByRole("button", { name: "Run now" })).toBeDisabled();
    expect(screen.getByRole("status")).toHaveTextContent("Wait for the full sync to finish.");

    syncState.apply(syncEvent("completed"));
    await waitFor(() => expect(screen.getByRole("button", { name: "Run now" })).toBeEnabled());
    expect(screen.queryByText("Wait for the full sync to finish.")).not.toBeInTheDocument();
  });

  it("keeps showing Stopping from the accepted stop until the run ends", async () => {
    assetsArtState.apply(assetsArtEvent("started", { total: 1 }));
    renderWithQueryClient(OperationsPopup);
    await fireEvent.click(await screen.findByRole("button", { name: "Stop" }));
    await waitFor(() => expect(stopAssets).toHaveBeenCalled());
    const stopping = await screen.findByRole("button", { name: "Stopping..." });
    // The stop request has settled; only the end of the run clears "Stopping".
    await waitFor(() => expect(queryClient.isMutating()).toBe(0));
    await new Promise((resolve) => {
      setTimeout(resolve, 0);
    });
    expect(stopping).toBeDisabled();
    expect(screen.queryByRole("button", { name: "Stop" })).not.toBeInTheDocument();

    assetsArtState.apply(assetsArtEvent("stopped"));
    expect(await screen.findByRole("button", { name: "Clear results" })).toBeEnabled();
  });

  it("closes cleanly and returns focus to the control that opened it", async () => {
    const opener = document.createElement("button");
    document.body.append(opener);
    opener.focus();
    const view = renderWithQueryClient(OperationsPopup);
    await screen.findByRole("checkbox", { name: /Movies/ });
    view.unmount();
    expect(opener).toHaveFocus();
    opener.remove();
  });

  it("describes a saved schedule's themes, and its art matched perfectly", async () => {
    const { config } = SAVED_SCHEDULE;
    schedules.value = [
      assetsSchedule({
        config: {
          ...config,
          include_unmonitored: false,
          art: { ...config.art!, threshold: PERFECT_MATCH_ONLY },
        },
      }),
      assetsSchedule({
        id: 6,
        name: "Music",
        enabled: false,
        config: { ...config, art: null, themes: { source_order: ["themerrdb"] } },
      }),
    ];
    renderWithQueryClient(OperationsPopup);
    const rows = await assetsPanel().findAllByRole("button", { name: / · Next: / });
    for (const row of rows) {
      await fireEvent.click(row);
    }
    expect(assetsPanel().getByText("Include unmonitored: No")).toBeInTheDocument();
    expect(assetsPanel().getByText("Threshold: Perfect match")).toBeInTheDocument();
    expect(assetsPanel().getByText("Theme sources: ThemerrDB")).toBeInTheDocument();
    expect(assetsPanel().getAllByText(/^Art sources/)).toHaveLength(1);
    expect(assetsPanel().getByText("Disabled")).toBeInTheDocument();
  });

  it("changes which sources art and themes use and their order", async () => {
    renderWithQueryClient(OperationsPopup);
    await screen.findByRole("checkbox", { name: /Movies/ });
    await fireEvent.click(screen.getByRole("checkbox", { name: "Select all libraries" }));
    await fireEvent.click(screen.getByRole("checkbox", { name: "Poster" }));
    const art = within(screen.getByRole("region", { name: "Art" }));
    const themes = within(screen.getByRole("region", { name: "Themes" }));
    await fireEvent.input(art.getByRole("slider"), { target: { value: "9" } });
    await fireEvent.click(art.getByRole("checkbox", { name: "Local art matching" }));
    await fireEvent.keyDown(art.getByRole("button", { name: "Move OvertureDB" }), {
      key: "ArrowUp",
    });
    await fireEvent.click(themes.getByRole("checkbox", { name: "YouTube search" }));
    await fireEvent.keyDown(themes.getByRole("button", { name: "Move ThemerrDB" }), {
      key: "ArrowUp",
    });
    await fireEvent.input(screen.getByRole("spinbutton"), { target: { value: "" } });
    await fireEvent.click(screen.getByRole("button", { name: "Run now" }));

    await waitFor(() =>
      expect(startAssets).toHaveBeenCalledWith(
        expect.objectContaining({
          skip_recent_val: 0,
          art: expect.objectContaining({ source_order: ["overturedb", "current_selection"] }),
          themes: { source_order: ["current_selection", "themerrdb", "overturedb"] },
        }),
      ),
    );
  });

  it("runs art alone with themes turned off, and says a workflow already runs", async () => {
    startAssets.mockResolvedValue({ art: "already_running", themes: "not_requested" });
    renderWithQueryClient(OperationsPopup);
    await screen.findByRole("checkbox", { name: /Movies/ });
    await fireEvent.click(screen.getByRole("checkbox", { name: "Select all libraries" }));
    await fireEvent.click(screen.getByRole("checkbox", { name: "Poster" }));
    await fireEvent.click(
      within(screen.getByRole("region", { name: "Themes" })).getByRole("checkbox", {
        name: "Enabled",
      }),
    );
    await fireEvent.click(screen.getByRole("button", { name: "Run now" }));
    expect(await screen.findByText("Art is already running.")).toBeInTheDocument();
    expect(assetsThemesState.running).toBe(false);
  });

  it("says themes already run, and clears art's results alone", async () => {
    startAssets.mockResolvedValue({ art: "not_requested", themes: "already_running" });
    renderWithQueryClient(OperationsPopup);
    await screen.findByRole("checkbox", { name: /Movies/ });
    await fireEvent.click(screen.getByRole("checkbox", { name: "Select all libraries" }));
    await fireEvent.click(screen.getByRole("checkbox", { name: "Poster" }));
    await fireEvent.click(screen.getByRole("button", { name: "Run now" }));
    expect(await screen.findByText("Themes are already running.")).toBeInTheDocument();

    assetsThemesState.reset();
    assetsArtState.apply(assetsArtEvent("completed", { finished_at: "2026-09-09T12:00:00Z" }));
    reads.clearJobSnapshot.mockClear();
    await fireEvent.click(await screen.findByRole("button", { name: "Clear results" }));
    await waitFor(() => expect(reads.clearJobSnapshot).toHaveBeenCalledTimes(1));
  });

  it("stops themes alone, then clears both workflows' results", async () => {
    startAssets.mockResolvedValue({ art: "not_requested", themes: "already_running" });
    assetsArtState.apply(assetsArtEvent("completed", { finished_at: "2026-09-09T12:00:00Z" }));
    assetsThemesState.apply(assetsThemesEvent("started"));
    renderWithQueryClient(OperationsPopup);
    await fireEvent.click(await screen.findByRole("button", { name: "Stop" }));
    await waitFor(() =>
      expect(stopAssets).toHaveBeenCalledWith({ body: { art: false, themes: true } }),
    );
    expect(assetsArtState.stopping).toBe(false);
    assetsThemesState.apply(
      assetsThemesEvent("completed", { finished_at: "2026-09-09T12:00:00Z" }),
    );
    reads.clearJobSnapshot.mockClear();
    await fireEvent.click(await screen.findByRole("button", { name: "Clear results" }));
    await waitFor(() => expect(reads.clearJobSnapshot).toHaveBeenCalledTimes(2));
  });

  it("says when a schedule lacks a name or a time", async () => {
    renderWithQueryClient(OperationsPopup);
    await screen.findByRole("checkbox", { name: /Movies/ });
    await fireEvent.click(screen.getByRole("checkbox", { name: "Select all libraries" }));
    await fireEvent.click(screen.getByRole("checkbox", { name: "Poster" }));
    const save = screen.getByRole("button", { name: "Save schedule" });
    expect(save).toHaveAttribute("title", "Name the schedule");
    await fireEvent.input(screen.getByPlaceholderText("Nightly assets"), {
      target: { value: "Nightly" },
    });
    await fireEvent.input(assetsPanel().getByLabelText("Cron expression"), {
      target: { value: " " },
    });
    expect(save).toHaveAttribute("title", "Choose when it runs");
    expect(save).toBeDisabled();
  });

  it("shows what a queued or waiting schedule waits for, and removes one", async () => {
    schedules.value = [
      assetsSchedule({ id: 1, name: "One", run_status: "queued", waiting_for: "Sync" }),
      assetsSchedule({ id: 2, name: "Two", run_status: "queued" }),
      assetsSchedule({ id: 3, name: "Three", run_status: "waiting" }),
    ];
    renderWithQueryClient(OperationsPopup);
    expect(await assetsPanel().findByText("Queued behind Sync")).toBeInTheDocument();
    expect(assetsPanel().getByText("Queued")).toBeInTheDocument();
    expect(assetsPanel().getByText("Waiting for a busy job")).toBeInTheDocument();

    await fireEvent.click(assetsPanel().getAllByRole("button", { name: "Remove schedule" })[1]!);
    await answerConfirmation(true);
    await waitFor(() => expect(deleteAssetsSchedule).toHaveBeenCalledWith(2));
  });

  it("turns a schedule off, and reads the schedules again after a failure", async () => {
    schedules.value = [SAVED_SCHEDULE];
    reads.listAssetsSchedules.mockRejectedValueOnce(new ApiError("Schedules unavailable", 403));
    renderWithQueryClient(OperationsPopup);
    await retryEach("Schedules");
    await fireEvent.click(await assetsPanel().findByRole("checkbox", { name: "Nightly" }));
    await waitFor(() =>
      expect(updateAssetsSchedule).toHaveBeenCalledWith(
        5,
        expect.objectContaining({ enabled: false }),
      ),
    );
  });

  it("leaves the collections chosen aside while the sidebar's items are", async () => {
    settingsState.load(
      appSettings({ media_servers: mediaServers("plex"), collections_supported: true }),
    );
    showInSidebar({ current: { type: "movie", itemIds: [7] } });
    renderWithQueryClient(OperationsPopup);
    const sagas = await assetsPanel().findByRole("checkbox", { name: "Sagas" });
    await fireEvent.click(sagas);
    expect(sagas).toBeChecked();
    await fireEvent.click(screen.getByRole("checkbox", { name: /Current sidebar items/ }));
    expect(assetsPanel().getByRole("checkbox", { name: "Sagas" })).not.toBeChecked();
  });
});
