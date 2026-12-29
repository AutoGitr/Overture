import { beforeEach, expect, it } from "vitest";
import { createFolderScope } from "../../../../lib/features/operations/folderScope.svelte";
import { queryClient } from "../../../../lib/rest/queryClient";
import { mockFetchRoutes } from "../../../helpers/fetch";
import { construct } from "../../../helpers/render";
import { showInSidebar } from "../../../helpers/sidebar";

async function scope() {
  const made = construct(() => createFolderScope("test", () => true));
  await expect.poll(() => made.ready).toBe(true);
  return made;
}

beforeEach(() => {
  queryClient.clear();
  localStorage.clear();
  showInSidebar({ current: null });
  mockFetchRoutes({ "/api/library/folder-roots": { movies: ["/movies"], shows: ["/shows"] } });
});

it("visits the chosen roots of either kind", async () => {
  const folders = await scope();
  folders.choose({ movies: [], shows: ["/shows"] });
  expect(folders.hasShows).toBe(true);
  expect(folders.request()).toEqual({ movie_folders: [], show_folders: ["/shows"] });
  folders.choose({ movies: ["/movies"], shows: ["/shows"] });
  expect(folders.request()).toEqual({ movie_folders: ["/movies"], show_folders: ["/shows"] });
  folders.choose({ movies: [], shows: [] });
  expect(folders.hasSelection).toBe(false);
});

it("visits what the sidebar lists, or nothing while it lists no titles", async () => {
  const folders = await scope();
  folders.useSidebarItems = true;
  expect(folders.hasSelection).toBe(false);
  expect(folders.request()).toEqual({ item_ids: [] });
  showInSidebar({ current: { type: "show", itemIds: [4] } });
  expect(folders.hasShows).toBe(true);
  expect(folders.request()).toEqual({ item_ids: [4] });
});
