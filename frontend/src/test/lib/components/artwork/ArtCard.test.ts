import { fireEvent, render, screen } from "@testing-library/svelte";
import { describe, expect, it, vi } from "vitest";
import ArtCard from "../../../../lib/components/artwork/ArtCard.svelte";
import { artCandidate } from "../../../helpers/fixtures";

describe("ArtCard", () => {
  it("names a candidate's source and the OvertureDB poster style it is", () => {
    render(ArtCard, {
      art: artCandidate({ source: "tpdb", poster_style: "matte", width: 2000, height: 3000 }),
      onSelect: vi.fn(),
    });

    expect(
      screen.getByRole("button", { name: "Use matte poster artwork 2000x3000 from TPDb" }),
    ).toHaveTextContent("TPDb | Matte | 2000x3000");
  });

  it("names no source for a candidate without one", () => {
    render(ArtCard, { art: artCandidate({ source: null }), onSelect: vi.fn() });

    expect(screen.getByRole("button", { name: "Use artwork 1000x1500" })).toBeInTheDocument();
  });

  it("leaves the source to a grid titled by it", () => {
    render(ArtCard, { art: artCandidate(), showSource: false, onSelect: vi.fn() });

    expect(
      screen.getByRole("button", { name: "Use artwork 1000x1500 from TMDB" }),
    ).toHaveTextContent(/^1000x1500$/);
  });

  it("chooses the artwork, naming no size it does not know", async () => {
    const onSelect = vi.fn();
    const art = artCandidate({ width: null, height: null, perfect_match: true });
    render(ArtCard, { art, showSource: false, onSelect });

    await fireEvent.click(screen.getByRole("button", { name: "Use artwork from TMDB" }));

    expect(onSelect).toHaveBeenCalledWith(art);
    expect(screen.getByText("Perfect match")).toBeInTheDocument();
  });

  it("shows how far an artwork is from the local file", () => {
    render(ArtCard, { art: artCandidate({ hamming: 4 }), onSelect: vi.fn() });

    expect(screen.getByText("d=4")).toHaveClass("badge");
  });

  it("credits the creator, and shows the original when there is no smaller image", async () => {
    const art = artCandidate({
      source: "mediux",
      creator: "maker",
      preview_url: "https://images.test/small.avif",
    });
    const { container } = render(ArtCard, { art, showSource: false, onSelect: vi.fn() });

    expect(
      screen.getByRole("button", { name: "Use artwork 1000x1500 from Mediux by maker" }),
    ).toHaveTextContent(/^by maker \| 1000x1500$/);
    const image = () => container.querySelector("img");
    expect(image()).toHaveAttribute("src", "https://images.test/small.avif");
    await fireEvent.error(image()!);
    expect(image()).toHaveAttribute("src", art.url);
    await fireEvent.error(image()!);
    expect(screen.getByText("No preview")).toBeInTheDocument();
  });
});
