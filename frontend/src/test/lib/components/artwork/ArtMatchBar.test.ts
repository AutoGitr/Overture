import { fireEvent, render, screen } from "@testing-library/svelte";
import { beforeEach, describe, expect, it, vi } from "vitest";
import ArtMatchBar from "../../../../lib/components/artwork/ArtMatchBar.svelte";
import { readMatchThreshold } from "../../../../lib/utils/artwork/matchDistance";
import { artCandidate, artMatchResponse } from "../../../helpers/fixtures";

function renderBar({ data, error = null }: Partial<{ data: object; error: Error | null }> = {}) {
  render(ArtMatchBar, {
    match: { data: data && artMatchResponse(data), error },
    threshold: 3,
    artType: "poster",
    saving: false,
    pending: false,
    onmatch: vi.fn(),
  });
}

describe("ArtMatchBar", () => {
  beforeEach(() => localStorage.clear());

  it("marks a match apart from finding none", () => {
    renderBar({ data: { matches: [artCandidate()], status: "Matches the local file" } });
    const mark = screen.getByText("Matches the local file").previousElementSibling;
    expect(mark).toHaveClass("text-success");

    renderBar({ data: { matches: [], status: "No match" } });
    expect(screen.getByText("No match").previousElementSibling).toHaveClass("text-warning");
  });

  it("shows a match's failure without a mark", () => {
    renderBar({ error: new Error("TMDB is away") });
    expect(screen.getByText("Error - TMDB is away").previousElementSibling).toBeNull();
  });

  it.each([
    ["8", 8],
    ["15", 10],
    ["-2", 0],
    ["2.7", 3],
    ["", 3],
  ])("keeps a distance of %j as %i for the next slot", async (typed, kept) => {
    renderBar();
    const distance = screen.getByLabelText(/^Distance/);
    await fireEvent.input(distance, { target: { value: typed } });
    await fireEvent.change(distance);
    expect(distance).toHaveValue(kept);
    expect(readMatchThreshold()).toBe(kept);
  });
});
