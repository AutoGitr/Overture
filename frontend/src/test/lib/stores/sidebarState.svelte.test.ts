import { expect, it } from "vitest";
import { sidebarState } from "../../../lib/stores/sidebarState.svelte";

it("keeps what a newer list shows when the list before it leaves", () => {
  const first = { view: "movies", current: null, listedCollections: null, records: null };
  const second = { ...first, view: "shows" };
  const leaveFirst = sidebarState.show(first);
  const leaveSecond = sidebarState.show(second);
  leaveFirst();
  expect(sidebarState.view).toBe("shows");
  leaveSecond();
  expect(sidebarState.view).toBeNull();

  const leaveSearch = sidebarState.search({ results: [], records: [] });
  const leaveNewest = sidebarState.search({ results: [{ kind: "item", id: 1 }], records: [] });
  leaveSearch();
  expect(sidebarState.tmdbResults).toEqual([{ kind: "item", id: 1 }]);
  leaveNewest();
  expect(sidebarState.tmdbResults).toBeNull();
});
