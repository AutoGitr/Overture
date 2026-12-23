import { beforeEach, describe, expect, it } from "vitest";
import { assetIssue, renamerEvent } from "../../helpers/fixtures";
import { renamerState } from "../../../lib/stores/renamerState.svelte";

describe("renamerState", () => {
  beforeEach(() => renamerState.reset());

  it("preselects only free slots suggested by name", () => {
    renamerState.apply(
      renamerEvent("progress", {
        results: [
          assetIssue(),
          assetIssue({ current_filename: "IMG_1.jpg", potential_false_positive: true }),
          assetIssue({
            current_filename: "folder.jpg",
            conflict: true,
            conflict_with: "cover.jpg",
          }),
        ],
      }),
    );

    expect(renamerState.items.map((found) => found.selected)).toEqual([true, false, false]);
  });

  it("applies rename results for renamed, conflict, and failed status", () => {
    renamerState.apply(
      renamerEvent("progress", {
        results: [
          assetIssue({ current_path: "/media/Movie/1.jpg" }),
          assetIssue({ current_path: "/media/Movie/2.jpg" }),
          assetIssue({ current_path: "/media/Movie/3.jpg" }),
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
    renamerState.apply(
      renamerEvent("progress", {
        results: paths.map((current_path) =>
          assetIssue({ current_path, potential_false_positive: current_path === "/d.jpg" }),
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
