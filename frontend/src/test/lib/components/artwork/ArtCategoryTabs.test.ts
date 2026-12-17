import { fireEvent, render, screen } from "@testing-library/svelte";
import { expect, it, vi } from "vitest";
import ArtCategoryTabs, {
  ART_TABS,
} from "../../../../lib/components/artwork/ArtCategoryTabs.svelte";

it("opens the kind of art chosen", async () => {
  const onselect = vi.fn();
  render(ArtCategoryTabs, {
    tabs: ART_TABS,
    active: "poster",
    statuses: {},
    notes: {},
    clearable: {},
    onselect,
  });
  await fireEvent.click(screen.getByRole("tab", { name: /Background/ }));
  expect(onselect).toHaveBeenCalledWith("background");
});
