import { describe, expect, it } from "vitest";
import { assetIssue } from "../../../helpers/fixtures";
import type { SelectableAssetIssue } from "../../../../lib/stores/renamerState.svelte";
import { assetRenameRequests } from "../../../../lib/features/operations/renamerPopup";

function issue(overrides: Partial<SelectableAssetIssue> = {}): SelectableAssetIssue {
  return {
    ...assetIssue(),
    current_path: "/movies/a.jpg",
    suggested_path: "/movies/poster.jpg",
    current_filename: "a.jpg",
    suggested_filename: "poster.jpg",
    folder: "/movies",
    type: "poster",
    width: 1000,
    height: 1500,
    potential_false_positive: false,
    selected: true,
    renamed: false,
    conflict: false,
    ...overrides,
  };
}

describe("assetRenameRequests", () => {
  it("maps issues to current/suggested path pairs", () => {
    expect(assetRenameRequests([issue()])).toEqual([
      { current_path: "/movies/a.jpg", suggested_path: "/movies/poster.jpg" },
    ]);
  });
});
