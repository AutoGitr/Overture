import { answerConfirmation } from "../../../helpers/notifications";
import { fireEvent, screen, waitFor, within } from "@testing-library/svelte";
import { assetIssue, renamerEvent } from "../../../helpers/fixtures";
import type { AssetIssue } from "../../../../generated/ws";
import { beforeEach, describe, expect, it, vi } from "vitest";
import OperationsPopup from "../../../../lib/popups/OperationsPopup.svelte";
import { queryClient } from "../../../../lib/rest/queryClient";
import { renamerState } from "../../../../lib/stores/renamerState.svelte";
import { uiState } from "../../../../lib/stores/uiState.svelte";
import { renderWithQueryClient } from "../../../helpers/render";

const { startScan, stopScan, clearJobSnapshot, deleteAssets, getFolderRoots, renameAssets } =
  vi.hoisted(() => ({
    clearJobSnapshot: vi.fn(),
    startScan: vi.fn(),
    stopScan: vi.fn(),
    deleteAssets: vi.fn(),
    getFolderRoots: vi.fn(),
    renameAssets: vi.fn(),
  }));
vi.mock("../../../../generated/rest/sdk.gen", () => ({
  startScan,
  stopScan,
  clearJobSnapshot,
  deleteAssets,
  getFolderRoots,
  renameAssets,
}));

describe("RenamerTab results", () => {
  beforeEach(() => {
    queryClient.clear();
    renamerState.reset();
    uiState.openOperations("renamer");
    getFolderRoots.mockResolvedValue({ movies: ["/movies"], shows: [] });
  });

  it("applies successful asset renames to the completed scan", async () => {
    renamerState.handleCompleted(
      renamerEvent({
        finished_at: "2026-09-05T12:00:00Z",
        issues: [
          {
            ...assetIssue(),
            conflict: false,
            current_filename: "movie.jpg",
            current_path: "/movies/Movie/movie.jpg",
            folder: "/movies/Movie",
            height: 1500,
            suggested_filename: "poster.jpg",
            potential_false_positive: false,
            suggested_path: "/movies/Movie/poster.jpg",
            type: "poster",
            width: 1000,
          },
        ],
      }),
    );
    renameAssets.mockResolvedValue({
      results: [{ current_path: "/movies/Movie/movie.jpg", status: "renamed" }],
    });
    renderWithQueryClient(OperationsPopup);

    await fireEvent.click(await screen.findByRole("button", { name: "Rename 1 File" }));

    await waitFor(() => expect(renamerState.items[0]?.renamed).toBe(true));
    expect(renameAssets).toHaveBeenCalledWith(
      expect.objectContaining({
        body: {
          renames: [
            {
              current_path: "/movies/Movie/movie.jpg",
              suggested_path: "/movies/Movie/poster.jpg",
            },
          ],
          snapshot_finished_at: "2026-09-05T12:00:00Z",
        },
      }),
    );
  });

  it("deletes a conflicting file it cannot rename, once confirmed", async () => {
    renamerState.handleCompleted(
      renamerEvent({
        finished_at: "2026-09-05T12:00:00Z",
        issues: [
          assetIssue({
            conflict: true,
            conflict_with: "poster.jpg",
            current_filename: "folder.jpg",
            current_path: "/movies/Movie/folder.jpg",
            folder: "/movies/Movie",
            suggested_filename: "poster.jpg",
            suggested_path: "/movies/Movie/poster.jpg",
            potential_false_positive: false,
          }),
        ],
      }),
    );
    deleteAssets.mockResolvedValue({
      results: [{ current_path: "/movies/Movie/folder.jpg", status: "deleted" }],
    });
    renderWithQueryClient(OperationsPopup);

    expect(await screen.findByRole("button", { name: "Delete 0 Files" })).toBeDisabled();
    await fireEvent.click(screen.getByRole("checkbox", { name: /^folder[.]jpg/ }));
    expect(screen.getByRole("button", { name: "Rename 0 Files" })).toBeDisabled();
    await fireEvent.click(screen.getByRole("button", { name: "Delete 1 File" }));
    await fireEvent.click(await screen.findByRole("button", { name: "Delete" }));

    await waitFor(() => expect(renamerState.items[0]?.deleted).toBe(true));
    expect(deleteAssets).toHaveBeenCalledWith(
      expect.objectContaining({
        body: {
          paths: ["/movies/Movie/folder.jpg"],
          snapshot_finished_at: "2026-09-05T12:00:00Z",
        },
      }),
    );
    expect(renameAssets).not.toHaveBeenCalled();
  });

  it("selects renamer rows by range, and acts only on the kinds shown", async () => {
    const issue = assetIssue({
      conflict: false,
      folder: "/movies/Movie",
      height: 1500,
      suggested_filename: "poster.jpg",
      potential_false_positive: false,
      type: "poster",
      width: 1000,
    });
    renamerState.handleCompleted(
      renamerEvent({
        finished_at: "2026-09-05T12:00:00Z",
        issues: ["a", "b", "c", "d"].map((name, index) => ({
          ...issue,
          current_filename: `${name}.jpg`,
          current_path: `/movies/Movie/${name}.jpg`,
          suggested_path: `/movies/Movie/${name}-poster.jpg`,
          type: index === 3 ? "background" : "poster",
        })),
      }),
    );
    renderWithQueryClient(OperationsPopup);
    const header = await screen.findByRole("checkbox", { name: "Deselect all issues" });
    const row = (name: string) =>
      screen.getByRole("checkbox", { name: new RegExp(`^${name}[.]jpg`) });

    await fireEvent.click(header);
    expect(header).not.toBeChecked();
    expect(screen.getByRole("button", { name: "Rename 0 Files" })).toBeDisabled();

    await fireEvent.click(row("a"));
    await fireEvent.click(row("c"), { shiftKey: true });
    for (const box of [row("a"), row("b"), row("c")]) expect(box).toBeChecked();
    expect(row("d")).not.toBeChecked();
    expect(header).toBePartiallyChecked();
    expect(screen.getByRole("button", { name: "Rename 3 Files" })).toBeEnabled();

    const kinds = screen.getByRole("group", { name: "Show issues by kind" });
    const poster = within(kinds).getByRole("button", { name: /Poster/ });
    expect(poster).toHaveAttribute("aria-pressed", "true");
    await fireEvent.click(poster);
    expect(poster).toHaveAttribute("aria-pressed", "false");
    expect(screen.queryByRole("checkbox", { name: /^a[.]jpg/ })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Rename 0 Files" })).toBeDisabled();
    expect(screen.getByText(/3 more checked but hidden/)).toBeVisible();
    await fireEvent.click(header);
    expect(row("d")).toBeChecked();
    expect(screen.getByRole("button", { name: "Rename 1 File" })).toBeEnabled();

    await fireEvent.click(poster);
    expect(screen.getByRole("button", { name: "Rename 4 Files" })).toBeEnabled();
  });

  it("says what each issue needs before it is renamed, and what became of it", async () => {
    const issue = (name: string, overrides: Partial<AssetIssue>) =>
      assetIssue({ current_filename: name, current_path: `/media/Movie/${name}`, ...overrides });
    renamerState.handleCompleted(
      renamerEvent({
        finished_at: "2026-09-05T12:00:00Z",
        issues: [
          issue("a.jpg", { potential_false_positive: true, width: undefined, height: undefined }),
          issue("b.jpg", { conflict: true }),
          issue("c.jpg", { rename_error: "Permission denied" }),
        ],
      }),
    );
    renderWithQueryClient(OperationsPopup);

    expect(await screen.findByText(/^Warning: /)).toBeInTheDocument();
    expect(screen.getAllByText("1000x1500")).toHaveLength(2);
    expect(screen.getByTitle("Another file already fills this slot")).toBeInTheDocument();
    expect(screen.getByText("Error")).toHaveAttribute("title", "Permission denied");
  });

  it("needs a folder and a kind of file to look for", async () => {
    localStorage.clear();
    renderWithQueryClient(OperationsPopup);
    const scan = await screen.findByRole("button", { name: "Scan" });
    const folder = await screen.findByRole("checkbox", { name: "/movies" });
    if (!(folder as HTMLInputElement).checked) await fireEvent.click(folder);
    const types = ["Poster", "Background", "Themes"];
    for (const name of types) {
      const type = screen.getByRole("checkbox", { name });
      expect(type).toBeChecked();
      await fireEvent.click(type);
    }
    expect(scan).toHaveAttribute("title", "Choose an asset type");

    await fireEvent.click(screen.getByRole("checkbox", { name: "Themes" }));
    startScan.mockResolvedValue({ status: "started" });
    stopScan.mockResolvedValue({ status: "stopping" });
    await fireEvent.click(scan);
    await waitFor(() =>
      expect(startScan).toHaveBeenCalledWith(
        expect.objectContaining({ body: expect.objectContaining({ art_types: ["theme"] }) }),
      ),
    );
    await fireEvent.click(await screen.findByRole("button", { name: "Stop" }));
    await waitFor(() => expect(renamerState.stopping).toBe(true));
  });

  it("says why files could not be renamed or deleted, and deletes none unconfirmed", async () => {
    renamerState.handleCompleted(
      renamerEvent({ finished_at: "2026-09-05T12:00:00Z", issues: [assetIssue()] }),
    );
    const renaming = Promise.withResolvers<never>();
    const deleting = Promise.withResolvers<never>();
    renameAssets.mockReturnValue(renaming.promise);
    deleteAssets.mockClear().mockReturnValue(deleting.promise);
    renderWithQueryClient(OperationsPopup);

    const rename = await screen.findByRole("button", { name: "Rename 1 File" });
    const remove = screen.getByRole("button", { name: "Delete 1 File" });
    await fireEvent.click(rename);
    await waitFor(() => expect(remove).toBeDisabled());
    renaming.reject(new Error("Read-only folder"));
    expect(await screen.findByText("Read-only folder")).toBeInTheDocument();

    await fireEvent.click(remove);
    await answerConfirmation(false);
    expect(deleteAssets).not.toHaveBeenCalled();
    await fireEvent.click(remove);
    await answerConfirmation(true);
    await waitFor(() => expect(remove).toHaveAttribute("aria-busy", "true"));
    expect(rename).toBeDisabled();
    deleting.reject(new Error("Still read-only"));
    expect(await screen.findByText("Still read-only")).toBeInTheDocument();
  });

  it("clears a finished scan's results", async () => {
    clearJobSnapshot.mockResolvedValue({ cleared: true });
    renamerState.handleCompleted(
      renamerEvent({ finished_at: "2026-09-05T12:00:00Z", issues: [], total: 4 }),
    );
    renderWithQueryClient(OperationsPopup);
    expect(await screen.findByRole("button", { name: "Clear results" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Rename/ })).toBeNull();
    await fireEvent.click(screen.getByRole("button", { name: "Clear results" }));
    await waitFor(() => expect(clearJobSnapshot).toHaveBeenCalled());
  });
});
