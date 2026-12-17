import { fireEvent, render, screen } from "@testing-library/svelte";
import { describe, expect, it, vi } from "vitest";
import ArtMatchBar from "../../../../lib/components/artwork/ArtMatchBar.svelte";
import { ArtMatch } from "../../../../lib/utils/artwork/artMatch.svelte";

function renderBar(match: Partial<ArtMatch>) {
  const shown = Object.assign(new ArtMatch(vi.fn()), { ran: true, ...match });
  render(ArtMatchBar, {
    match: shown,
    artType: "poster",
    saving: false,
    pending: false,
    onmatch: vi.fn(),
  });
  return shown;
}

describe("ArtMatchBar", () => {
  it("marks a settled match apart from one left to choose from", () => {
    renderBar({ settled: true, status: "Matches the local file" });
    const settled = screen.getByText("Matches the local file").previousElementSibling;
    expect(settled).toHaveClass("text-success");

    renderBar({ results: [], status: "No match" });
    expect(screen.getByText("No match").previousElementSibling).toHaveClass("text-warning");
  });

  it("shows a match's failure without a mark", () => {
    renderBar({ status: "TMDB is away" });
    expect(screen.getByText("TMDB is away").previousElementSibling).toBeNull();
  });

  it("keeps the distance it is given", async () => {
    const match = renderBar({});
    const distance = screen.getByLabelText(/^Distance/);
    await fireEvent.input(distance, { target: { value: "8" } });
    const save = vi.spyOn(match, "saveThreshold");
    await fireEvent.change(distance);
    expect(save).toHaveReturnedWith(8);
  });
});
