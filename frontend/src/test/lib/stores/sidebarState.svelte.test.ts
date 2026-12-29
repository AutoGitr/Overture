import { expect, it } from "vitest";
import { sidebarState } from "../../../lib/stores/sidebarState.svelte";

it("keeps what a newer list shows when the list before it leaves", () => {
  const first = { view: "movies", current: null, listedCollections: null, records: [] };
  const second = { ...first, view: "shows" };
  const leaveFirst = sidebarState.show(first);
  const leaveSecond = sidebarState.show(second);
  leaveFirst();
  expect(sidebarState.view).toBe("shows");
  leaveSecond();
  expect(sidebarState.view).toBeNull();

  const newest = [{ key: "item:1", slots: [], open: () => {} }];
  const leaveSearch = sidebarState.search({ records: [] });
  const leaveNewest = sidebarState.search({ records: newest });
  leaveSearch();
  expect(sidebarState.records).toEqual(newest);
  leaveNewest();
  expect(sidebarState.records).toEqual([]);
});
