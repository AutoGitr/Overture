import { beforeEach, describe, expect, it } from "vitest";
import { assetIssue, renamerEvent } from "../../helpers/fixtures";
import type { AssetIssue } from "../../../generated/ws";
import { renamerState } from "../../../lib/stores/renamerState.svelte";

function issue(overrides: Partial<AssetIssue> = {}): AssetIssue {
  return {
    ...assetIssue(),
    folder: "/media/Movie",
    current_path: "/media/Movie/cover.jpg",
    current_filename: "cover.jpg",
    suggested_path: "/media/Movie/poster.jpg",
    suggested_filename: "poster.jpg",
    potential_false_positive: false,
    type: "poster",
    conflict: false,
    width: 1000,
    height: 1500,
    ...overrides,
  };
}

describe("renamerState", () => {
  beforeEach(() => renamerState.reset());

  it("streams issues before the scan completes and keeps them", () => {
    renamerState.handleStarted(renamerEvent({ total: 2 }));
    renamerState.handleProgress(renamerEvent({ done: 1, issues_found: 1, issues: [issue()] }));
    const streamed = renamerState.items;

    expect(streamed).toEqual([expect.objectContaining({ current_filename: "cover.jpg" })]);
    expect(renamerState.found).toBe(1);

    renamerState.handleCompleted(renamerEvent({ done: 2, total: 2, issues_found: 1 }));

    expect(renamerState.items).toBe(streamed);
    expect(renamerState.items[0]?.selected).toBe(true);
  });

  it("marks completed scan issues as selected and counts errors", () => {
    renamerState.handleCompleted(
      renamerEvent({ finished_at: "finish", issues: [issue()], log_targets: { Error: 1 } }),
    );

    expect(renamerState.running).toBe(false);
    expect(renamerState.count("Error")).toBe(1);
    expect(renamerState.found).toBe(1);
    expect(renamerState.items[0]).toMatchObject({
      current_filename: "cover.jpg",
      selected: true,
    });
  });

  it("preselects only free slots suggested by name", () => {
    renamerState.handleCompleted(
      renamerEvent({
        issues: [
          issue(),
          issue({ current_filename: "IMG_1.jpg", potential_false_positive: true }),
          issue({ current_filename: "folder.jpg", conflict: true, conflict_with: "cover.jpg" }),
        ],
        issues_found: 3,
      }),
    );

    expect(renamerState.items.map((found) => found.selected)).toEqual([true, false, false]);
  });

  it("applies same-length terminal snapshot patches", () => {
    renamerState.handleCompleted(renamerEvent({ issues: [issue()] }));
    renamerState.handleCompleted(renamerEvent({ issues: [issue({ renamed: true })] }));

    expect(renamerState.items[0]?.renamed).toBe(true);
  });

  it("applies rename results for renamed, conflict, and failed status", () => {
    renamerState.handleCompleted(
      renamerEvent({
        issues: [
          issue({ current_path: "/media/Movie/1.jpg" }),
          issue({ current_path: "/media/Movie/2.jpg" }),
          issue({ current_path: "/media/Movie/3.jpg" }),
        ],
      }),
    );

    renamerState.applyRenameResults([
      {
        current_path: "/media/Movie/1.jpg",
        status: "renamed",
        suggested_path: "/media/Movie/poster.jpg",
        reason: null,
      },
      {
        current_path: "/media/Movie/2.jpg",
        status: "conflict",
        suggested_path: null,
        reason: "Already exists",
      },
      {
        current_path: "/media/Movie/3.jpg",
        status: "error",
        suggested_path: null,
        reason: "Permission denied",
      },
    ]);

    expect(renamerState.items[0]).toMatchObject({ renamed: true, rename_error: null });
    expect(renamerState.items[1]).toMatchObject({ conflict: true });
    expect(renamerState.items[2]).toMatchObject({ rename_error: "Permission denied" });
  });

  it("shows what became of each file a rename was asked for, leaving the others", () => {
    const paths = ["/a.jpg", "/b.jpg", "/c.jpg", "/d.jpg"];
    renamerState.handleCompleted(
      renamerEvent({
        issues: paths.map((current_path) =>
          issue({ current_path, potential_false_positive: current_path === "/d.jpg" }),
        ),
      }),
    );

    renamerState.applyRenameResults([
      { current_path: "/a.jpg", status: "error", reason: "Read-only" },
      { current_path: "/b.jpg", status: "error", reason: null },
    ] as Parameters<typeof renamerState.applyRenameResults>[0]);

    expect(renamerState.items.map((item) => item.rename_error ?? null)).toEqual([
      "Read-only",
      "Failed",
      null,
      null,
    ]);
    const counts = Object.fromEntries(renamerState.groups.map((group) => [group.key, group.count]));
    expect(counts).toMatchObject({
      "status:failed": 2,
      "status:ready": 1,
      "status:false_positive": 1,
    });
  });
});
