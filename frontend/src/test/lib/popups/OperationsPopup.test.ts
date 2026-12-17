import { fireEvent, screen } from "@testing-library/svelte";
import { beforeEach, describe, expect, it, vi } from "vitest";
import OperationsPopup from "../../../lib/popups/OperationsPopup.svelte";
import { queryClient } from "../../../lib/rest/queryClient";
import { renamerState } from "../../../lib/stores/renamerState.svelte";
import { auditState } from "../../../lib/stores/auditState.svelte";
import { syncState } from "../../../lib/stores/jobStates.svelte";
import { assetsArtState, assetsThemesState } from "../../../lib/stores/assetsJobState.svelte";
import { uiState } from "../../../lib/stores/uiState.svelte";
import { downloadState } from "../../../lib/stores/downloadState.svelte";
import { settingsState } from "../../../lib/stores/settingsState.svelte";
import { appSettings, assetsArtEvent, syncEvent } from "../../helpers/fixtures";
import { renderWithQueryClient } from "../../helpers/render";

vi.mock("../../../generated/rest/sdk.gen", () => ({
  getFolderRoots: vi.fn(async () => ({ movies: [], shows: [] })),
  getLibraries: vi.fn(async () => []),
  getCatalogStatus: vi.fn(async () => ({ enabled: true })),
  listAssetsSchedules: vi.fn(async () => []),
  listServerLibraries: vi.fn(async () => []),
  listSyncSchedules: vi.fn(async () => []),
}));

describe("OperationsPopup tab navigation", () => {
  beforeEach(() => {
    queryClient.clear();
    localStorage.clear();
    uiState.openOperations("assets");
    assetsArtState.reset();
    assetsThemesState.reset();
    syncState.reset();
    renamerState.reset();
    auditState.reset();
    downloadState.replaceSnapshot([]);
  });

  it("keeps each tab's purpose behind the help button", async () => {
    renderWithQueryClient(OperationsPopup);

    const help = screen.getByRole("button", { name: "What does this do?" });
    expect(help).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByText(/Finds and downloads art/)).not.toBeInTheDocument();

    await fireEvent.click(help);
    expect(help).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByText(/Finds and downloads art/)).toBeInTheDocument();

    await fireEvent.click(screen.getByRole("tab", { name: /Sync/i }));
    expect(screen.getByText(/Imports your media server's libraries/)).toBeInTheDocument();

    await fireEvent.click(help);
    expect(screen.queryByText(/Imports your media server's libraries/)).not.toBeInTheDocument();
  });

  it("offers no server operations without a media server", () => {
    settingsState.load(appSettings({ media_servers: [] }));
    renderWithQueryClient(OperationsPopup);

    expect(screen.getByRole("tab", { name: /Assets/ })).toBeInTheDocument();
    expect(screen.queryByRole("tab", { name: /Sync/ })).toBeNull();
    expect(screen.queryByRole("tab", { name: /Audit/ })).toBeNull();
    settingsState.reset();
  });

  it("leaves full sync free during independent downloads, without an Assets spinner", async () => {
    downloadState.trackQueuedItemJob({
      jobId: "independent",
      mediaItemId: 1,
      jobType: "art",
      artType: "poster",
    });
    renderWithQueryClient(OperationsPopup);

    expect(
      screen.getByRole("tab", { name: /Assets/i }).querySelector(".tab-badge"),
    ).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Stop" })).not.toBeInTheDocument();
    await fireEvent.click(screen.getByRole("tab", { name: /Sync/i }));

    expect(screen.queryByText(/Wait for/)).not.toBeInTheDocument();
  });

  it("renders with the initial tab and allows switching between all tabs", async () => {
    renderWithQueryClient(OperationsPopup);

    const assetsTab = screen.getByRole("tab", { name: /Assets/i });
    const syncTab = screen.getByRole("tab", { name: /Sync/i });
    const renamerTab = screen.getByRole("tab", { name: /Renamer/i });
    const auditTab = screen.getByRole("tab", { name: /Audit/i });

    expect(assetsTab).toHaveAttribute("aria-selected", "true");
    expect(syncTab).toHaveAttribute("aria-selected", "false");
    expect(renamerTab).toHaveAttribute("aria-selected", "false");
    expect(auditTab).toHaveAttribute("aria-selected", "false");

    // Switch to Sync
    await fireEvent.click(syncTab);
    expect(syncTab).toHaveAttribute("aria-selected", "true");
    expect(assetsTab).toHaveAttribute("aria-selected", "false");
    expect(uiState.operationsTab).toBe("sync");

    // Switch to Renamer
    await fireEvent.click(renamerTab);
    expect(renamerTab).toHaveAttribute("aria-selected", "true");
    expect(syncTab).toHaveAttribute("aria-selected", "false");
    expect(uiState.operationsTab).toBe("renamer");

    // Switch to Audit
    await fireEvent.click(auditTab);
    expect(auditTab).toHaveAttribute("aria-selected", "true");
    expect(renamerTab).toHaveAttribute("aria-selected", "false");
    expect(uiState.operationsTab).toBe("audit");

    // Switch back to Assets
    await fireEvent.click(assetsTab);
    expect(assetsTab).toHaveAttribute("aria-selected", "true");
    expect(auditTab).toHaveAttribute("aria-selected", "false");
    expect(uiState.operationsTab).toBe("assets");
  });

  it("shows running spinner badges on tab buttons when jobs are active", async () => {
    assetsArtState.handleStarted(assetsArtEvent({}));
    syncState.handleStarted(syncEvent({}));

    uiState.openOperations("renamer");
    renderWithQueryClient(OperationsPopup);

    const assetsTab = screen.getByRole("tab", { name: /Assets/i });
    const syncTab = screen.getByRole("tab", { name: /Sync/i });
    const renamerTab = screen.getByRole("tab", { name: /Renamer/i });

    expect(assetsTab.querySelector(".tab-badge")).toBeInTheDocument();
    expect(syncTab.querySelector(".tab-badge")).toBeInTheDocument();
    expect(renamerTab.querySelector(".tab-badge")).not.toBeInTheDocument();
  });

  it("shows Assets in place of an operation that needs a media server", () => {
    settingsState.load(appSettings({ media_servers: [] }));
    uiState.openOperations("sync");
    renderWithQueryClient(OperationsPopup);

    expect(screen.getByRole("tab", { name: /Assets/ })).toHaveAttribute("aria-selected", "true");
    settingsState.reset();
  });

  it("closes from its header", async () => {
    renderWithQueryClient(OperationsPopup);

    await fireEvent.click(screen.getByRole("button", { name: "Close popup" }));

    expect(uiState.openPopup).toBeNull();
  });
});
