import { beforeEach, describe, expect, it } from "vitest";
import { SidebarListing } from "../../../../lib/features/sidebar/sidebarListing.svelte";
import { queryClient } from "../../../../lib/rest/queryClient";
import { navigate } from "../../../../lib/router/routes";
import { settingsState } from "../../../../lib/stores/settingsState.svelte";
import { uiState } from "../../../../lib/stores/uiState.svelte";
import { mockFetchRoutes, type FetchCall } from "../../../helpers/fetch";
import { appSettings, catalogRow, catalogStatus, collection } from "../../../helpers/fixtures";
import { construct } from "../../../helpers/render";

const listing = () =>
  construct(() => new SidebarListing(() => ({ movies: [], shows: [], loading: false, error: "" })));

beforeEach(() => {
  queryClient.clear();
  localStorage.clear();
  uiState.searchField = "title";
  uiState.setCollectionListing("collections");
  settingsState.load(appSettings({ collections_supported: true, overturedb_browse: true }));
  mockFetchRoutes({
    "/api/catalog/status": catalogStatus(),
    "/api/collection-groups": [{ name: "Films", set: null }],
    "/api/collections": [
      collection({ id: 1, title: "Saga" }),
      collection({ id: 2, title: "Alien" }),
    ],
    "/api/catalog/catalog": ({ url }: FetchCall) =>
      Response.json([
        catalogRow({
          media_type: url.includes("media_type=show") ? "show" : "movie",
          title: url.includes("media_type=show") ? "Severance" : "Alien",
        }),
      ]),
  });
});

describe("library collections", () => {
  beforeEach(async () => navigate("/collections"));

  it("are listed in order, for operations and auto-advance alike", async () => {
    const shown = listing();
    expect(shown.listedCollections).toBeNull();
    expect(shown.records).toBeNull();
    await expect
      .poll(() => shown.listedCollections)
      .toEqual({ type: "movie", collectionIds: [2, 1] });
    expect(shown.records?.map((record) => record.key)).toEqual(["collection:2", "collection:1"]);
    expect(shown.currentGroup).toBeNull();
    uiState.searchField = "tmdb";
    expect(shown.records).toBeNull();
  });

  it("start their view over with another sort, which a list without it ignores", async () => {
    const shown = listing();
    const before = shown.view;
    shown.setSort("group", "asc");
    expect(shown.view).not.toBe(before);
    expect(shown.sort.field).toBe("group");
    uiState.setCollectionListing("groups");
    await navigate("/collections/groups/:groupName", { params: { groupName: "Films" } });
    await expect.poll(() => shown.currentGroup).toBe("Films");
    expect(shown.sort.field).not.toBe("group");
  });
});

it("lists titles for operations but not as records", async () => {
  await navigate("/movies");
  const shown = listing();
  expect(shown.current).toEqual({ type: "movie", itemIds: [] });
  expect(shown.listedCollections).toBeNull();
  expect(shown.records).toBeNull();
});

it("lists the catalog's entries of the tab shown", async () => {
  await navigate("/overturedb/shows");
  const shown = listing();
  await expect
    .poll(() => shown.records?.map((record) => record.key))
    .toEqual(["catalog:show:tmdb-348"]);
  expect(shown.catalogRows[0]?.title).toBe("Severance");
});

it("lists no entries while the catalog has not answered", async () => {
  mockFetchRoutes({ "/api/catalog/status": catalogStatus() });
  await navigate("/overturedb/movies");
  const shown = listing();
  await expect.poll(() => shown.catalog.browsable).toBe(true);
  expect(shown.records).toEqual([]);
});
