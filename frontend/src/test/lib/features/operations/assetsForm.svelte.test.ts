import { beforeEach, describe, expect, it } from "vitest";
import type { CollectionGroupRead, LibrarySectionRead } from "../../../../generated/rest/types.gen";
import {
  getCatalogStatusOptions,
  getLibrariesOptions,
  listCollectionGroupsOptions,
  listCollectionsOptions,
} from "../../../../generated/rest/@tanstack/svelte-query.gen";
import { AssetsForm } from "../../../../lib/features/operations/assetsForm.svelte";
import { queryClient } from "../../../../lib/rest/queryClient";
import { settingsState } from "../../../../lib/stores/settingsState.svelte";
import { chooseEveryCollection } from "../../../../lib/utils/popupSelection";
import { appSettings, assetsSchedule, catalogStatus, collection } from "../../../helpers/fixtures";
import { construct } from "../../../helpers/render";
import { showInSidebar } from "../../../helpers/sidebar";

const libraries: LibrarySectionRead[] = [
  { id: "1", title: "Movies", media_type: "movie", server_id: 1, count: 10 },
  { id: "2", title: "Shows", media_type: "show", server_id: 1, count: 4 },
];

/** The form, over what the server has answered already. */
function form({ catalog = true, mediux = true } = {}) {
  settingsState.load(appSettings({ mediux_art: mediux }));
  queryClient.setQueryData(getLibrariesOptions().queryKey, libraries);
  queryClient.setQueryData(getCatalogStatusOptions().queryKey, catalogStatus({ enabled: catalog }));
  queryClient.setQueryData(listCollectionGroupsOptions().queryKey, [
    { name: "Sagas" },
    { name: "Studios" },
  ] as CollectionGroupRead[]);
  queryClient.setQueryData(listCollectionsOptions().queryKey, [
    collection({ id: 7, title: "Alien", collection_group: "Sagas", managed: true }),
    collection({ id: 8, title: "Pixar", collection_group: "Studios", managed: true }),
  ]);
  return construct(() => new AssetsForm(() => true));
}

describe("AssetsForm", () => {
  beforeEach(() => {
    localStorage.clear();
    showInSidebar({ current: null });
  });

  it("can run only once libraries, art types and sources are chosen", () => {
    const assets = form();
    assets.config.enableThemes = false;
    expect(assets.blocker).not.toBeNull();

    assets.chooseLibraries(["1"]);
    expect(assets.blocker).not.toBeNull();

    assets.toggleArtType("poster");
    expect(assets.blocker).toBeNull();
    expect(assets.request()).toMatchObject({
      library_ids: ["1"],
      art: { art_types: ["poster"] },
      themes: null,
    });
  });

  it("drops season posters while no show library is selected", () => {
    const assets = form();
    assets.chooseLibraries(["1"]);
    assets.toggleArtType("season_poster");
    expect(assets.artTypesToRun).toEqual([]);

    assets.chooseLibraries(["1", "2"]);
    expect(assets.hasShowLibraries).toBe(true);
    expect(assets.artTypesToRun).toEqual(["season_poster"]);
  });

  it("leaves OvertureDB sources out while the catalog is off, without unselecting them", () => {
    const assets = form({ catalog: false });

    expect(assets.artSources.chosen).toContain("overturedb");
    expect(assets.artSources.active).not.toContain("overturedb");
    expect(assets.unavailableSources).toHaveProperty("overturedb");
  });

  it("offers Mediux last and unchosen, and keeps it chosen while it is off", () => {
    const assets = form();
    expect(assets.artSources.order.at(-1)).toBe("mediux");
    expect(assets.artSources.active).not.toContain("mediux");

    assets.artSources.toggle("mediux");
    expect(assets.artSources.active).toContain("mediux");
    assets.save();

    const off = form({ mediux: false });
    expect(off.artSources.chosen).toContain("mediux");
    expect(off.artSources.active).not.toContain("mediux");
  });

  it("always runs Current selection, and starts with it at its place when none is stored", () => {
    localStorage.setItem("assetsPopup_artSources_order", '["local_art_matching", "gone"]');
    localStorage.setItem("assetsPopup_artSources_chosen", '["local_art_matching", "gone"]');
    const assets = form();

    expect(assets.artSources.active).toEqual(["current_selection", "local_art_matching"]);
  });

  it("selects every library, or the sidebar's items instead", () => {
    const assets = form();
    assets.chooseLibraries(["1", "2"]);
    expect(assets.selectedLibraries).toEqual(["1", "2"]);

    assets.config.useSidebarItems = true;
    showInSidebar({ current: { type: "show", itemIds: [5, 6] } });
    expect(assets.hasSelectedLibraries).toBe(true);
    expect(assets.hasShowLibraries).toBe(true);
    expect(assets.request()).toMatchObject({ item_ids: [5, 6] });

    assets.chooseLibraries(["1"]);
    expect(assets.config.useSidebarItems).toBe(false);
    expect(assets.selectedLibraries).toEqual(["1"]);
  });

  it("loads a saved schedule's options for editing", () => {
    const assets = form();
    assets.load({
      library_ids: ["2", "gone"],
      item_ids: null,
      collection_ids: null,
      collection_groups: null,
      all_collections: false,
      include_unmonitored: true,
      skip_recent_val: 3,
      skip_recent_unit: "days",
      art: {
        art_types: ["background"],
        source_order: ["local_art_matching", "current_selection"],
        threshold: 4,
      },
      themes: null,
    });

    expect(assets.config).toMatchObject({
      includeUnmonitored: true,
      skipRecentVal: 3,
      skipRecentUnit: "days",
      enableArt: true,
      enableThemes: false,
      artTypes: ["background"],
      threshold: 4,
    });
    expect(assets.selectedLibraries).toEqual(["2"]);
    // A source the schedule leaves out sits below Current selection.
    expect(assets.artSources.order).toEqual([
      "local_art_matching",
      "mediux",
      "current_selection",
      "overturedb",
    ]);
    expect(assets.artSources.active).toEqual(["local_art_matching", "current_selection"]);
  });
});

describe("collection theme scope", () => {
  beforeEach(() => {
    localStorage.clear();
    showInSidebar({ current: null });
    showInSidebar({ listedCollections: null });
  });

  it("runs art and themes over the sidebar's collection rows", () => {
    showInSidebar({ listedCollections: { type: "movie", collectionIds: [12, 34] } });
    const assets = form();
    assets.config.useSidebarItems = true;
    assets.config.artTypes = ["poster"];
    expect(assets.blocker).toBeNull();
    expect(assets.request()).toMatchObject({
      collection_ids: [12, 34],
      art: { art_types: ["poster"] },
    });
    expect(assets.request()).not.toHaveProperty("library_ids");
    assets.config.enableThemes = false;
    expect(assets.blocker).toBeNull();
  });

  it("runs libraries and every collection, or the chosen groups, together", () => {
    const assets = form();
    assets.chooseLibraries(["1"]);
    assets.chooseCollections(chooseEveryCollection(true));
    assets.config.artTypes = ["poster", "season_poster"];

    expect(assets.blocker).toBeNull();
    expect(assets.request()).toMatchObject({
      library_ids: ["1"],
      all_collections: true,
      // A movie library has no seasons, and collections have none either.
      art: { art_types: ["poster"] },
    });

    assets.chooseCollections({ all: false, groups: ["Sagas"], ids: [] });
    expect(assets.request()).toMatchObject({ collection_groups: ["Sagas"] });
    expect(assets.request().all_collections).toBe(false);
  });

  it("leaves season art out of a run over collections alone", () => {
    const assets = form();
    assets.chooseCollections(chooseEveryCollection(true));
    assets.config.artTypes = ["poster", "season_poster"];
    expect(assets.request()).toMatchObject({
      library_ids: [],
      all_collections: true,
      art: { art_types: ["poster"] },
    });
  });

  it("loads a saved collection-group schedule into the Collections scope", () => {
    const assets = form();
    assets.load({
      ...assetsSchedule().config,
      library_ids: [],
      collection_groups: ["Studios", "gone"],
    });

    expect(assets.collectionChoice).toEqual({ all: false, groups: ["Studios"], ids: [] });
  });
  it("runs collections chosen one by one beside the chosen groups and libraries", () => {
    const assets = form();
    assets.chooseLibraries(["1"]);
    assets.config.artTypes = ["poster"];
    // A collection a chosen group covers is not sent apart from it.
    assets.chooseCollections({ all: false, groups: ["Sagas"], ids: [7, 8] });

    expect(assets.request()).toMatchObject({
      library_ids: ["1"],
      collection_groups: ["Sagas"],
      collection_ids: [8],
    });

    assets.chooseCollections(chooseEveryCollection(true));
    expect(assets.request().collection_ids).toBeNull();

    assets.chooseCollections(chooseEveryCollection(false));
    expect(assets.collectionsChosen).toBe(false);
  });

  it("chooses sources and their order", () => {
    const assets = form();
    assets.config.enableArt = false;
    assets.config.enableThemes = false;
    assets.chooseLibraries(["1"]);
    expect(assets.blocker).toBe("Turn on Art or Themes");

    expect(assets.themeSources.chosen).toContain("youtube_search");
    assets.themeSources.toggle("youtube_search");
    expect(assets.themeSources.active).not.toContain("youtube_search");
    assets.themeSources.move("youtube_search", "current_selection");
    expect(assets.themeSources.order[0]).toBe("youtube_search");
  });

  it("edits a schedule that runs only themes", () => {
    const assets = form();
    const { order } = assets.artSources;
    assets.load({
      ...assetsSchedule().config,
      art: null,
      themes: { source_order: ["youtube_search", "current_selection"] },
    });
    expect(assets.config.enableArt).toBe(false);
    expect(assets.config.enableThemes).toBe(true);
    expect(assets.artSources.order).toEqual(order);
    expect(assets.themeSources.active).toEqual(["youtube_search", "current_selection"]);
  });
});
