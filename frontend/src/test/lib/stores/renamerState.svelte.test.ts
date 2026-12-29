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

  it("groups issues by what became of them", () => {
    renamerState.apply(
      renamerEvent("progress", {
        results: [
          assetIssue({ renamed: true }),
          assetIssue({ deleted: true }),
          assetIssue({ rename_error: "Read-only" }),
          assetIssue({ conflict: true }),
          assetIssue({ potential_false_positive: true }),
          assetIssue(),
        ],
      }),
    );

    expect(
      renamerState.groups.filter(({ key }) => key.startsWith("status:")).map(({ label }) => label),
    ).toEqual(["Renamed", "Deleted", "Failed", "Conflict", "Possible false positive", "Ready"]);
  });
});
