import { render, screen } from "@testing-library/svelte";
import { expect, it, vi } from "vitest";
import SidebarItemsOption from "../../../../lib/components/operations/SidebarItemsOption.svelte";

it.each([
  [{ collectionIds: [1], sidebarItems: null }, "1 collection"],
  [{ collectionIds: [1, 2], sidebarItems: null }, "2 collections"],
  [{ sidebarItems: { type: "movie" as const, itemIds: [1] } }, "1 movie"],
  [{ sidebarItems: { type: "movie" as const, itemIds: [1, 2] } }, "2 movies"],
  [{ sidebarItems: { type: "show" as const, itemIds: [1] } }, "1 show"],
  [{ sidebarItems: { type: "show" as const, itemIds: [1, 2] } }, "2 shows"],
])("counts what the sidebar lists: %o", (props, count) => {
  render(SidebarItemsOption, { checked: false, onchange: vi.fn(), ...props });
  expect(screen.getByText(count)).toBeInTheDocument();
});
