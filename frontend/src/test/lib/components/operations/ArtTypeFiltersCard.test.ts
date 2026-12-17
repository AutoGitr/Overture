import { fireEvent, render, screen } from "@testing-library/svelte";
import { expect, it, vi } from "vitest";
import ArtTypeFiltersCard from "../../../../lib/components/operations/ArtTypeFiltersCard.svelte";

it("reports each kind ticked or cleared", async () => {
  const props = {
    artTypes: ["poster" as const],
    hasSelectedFolders: true,
    hasShowFolders: false,
    themeChecked: false,
    ontoggletype: vi.fn(),
    ontoggletheme: vi.fn(),
  };
  render(ArtTypeFiltersCard, props);
  await fireEvent.click(screen.getByRole("checkbox", { name: "Poster" }));
  await fireEvent.click(screen.getByRole("checkbox", { name: "Themes" }));
  expect(props.ontoggletype).toHaveBeenCalledWith("poster");
  expect(props.ontoggletheme).toHaveBeenCalledWith(true);
});
