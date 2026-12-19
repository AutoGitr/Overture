import { beforeEach, describe, expect, it } from "vitest";
import type { LibrarySectionRead } from "../../../../generated/rest/types.gen";
import { AssetsForm } from "../../../../lib/features/operations/assetsForm.svelte";
import { chooseEveryCollection } from "../../../../lib/utils/popupSelection";
import { assetsSchedule } from "../../../helpers/fixtures";
import { showInSidebar } from "../../../helpers/sidebar";

const movies: LibrarySectionRead[] = [
  { id: "1", title: "Movies", media_type: "movie", server_id: 1, count: 10 },
];
const shows: LibrarySectionRead[] = [
  { id: "2", title: "Shows", media_type: "movie", server_id: 1, count: 4 },
];

function form({ catalog = true, mediux = true } = {}) {
  return new AssetsForm({
    movieLibraries: () => movies,
    showLibraries: () => shows,
    librariesLoaded: () => true,
    catalogEnabled: () => catalog,
    mediuxEnabled: () => mediux,
    collectionGroups: () => ["Sagas", "Studios"],
    collections: () => [
      { id: 7, title: "Alien", group: "Sagas" },
      { id: 8, title: "Pixar", group: "Studios" },
    ],
  });
}

describe("AssetsForm", () => {
  beforeEach(() => {
    localStorage.clear();
    showInSidebar({ current: null });
  });

  it("can run only once libraries, art types and sources are chosen", () => {
    const assets = form();
    assets.config.enableThemes = false;
    expect(assets.canRun).toBe(false);

    assets.toggleLibrary("1");
    expect(assets.canRun).toBe(false);

    assets.toggleArtType("poster");
    expect(assets.canRun).toBe(true);
    expect(assets.request()).toMatchObject({
      library_ids: ["1"],
      art: { art_types: ["poster"] },
      themes: null,
    });
  });

  it("drops season posters while no show library is selected", () => {
    const assets = form();
    assets.toggleLibrary("1");
    assets.toggleArtType("season_poster");
    expect(assets.artTypesToRun).toEqual([]);

    assets.toggleLibrary("2");
    expect(assets.hasShowLibraries).toBe(true);
    expect(assets.artTypesToRun).toEqual(["season_poster"]);
  });

  it("leaves OvertureDB sources out while the catalog is off, without unselecting them", () => {
    const assets = form({ catalog: false });

    assets.toggleArtSource("overturedb");

    expect(assets.config.selectedArtSources).toContain("overturedb");
    expect(assets.activeArtSources).not.toContain("overturedb");
    expect(assets.unavailableSources).toHaveProperty("overturedb");
  });

  it("offers Mediux last and unchosen, and keeps it chosen while it is off", () => {
    const assets = form();
    expect(assets.config.artSourceOrder.at(-1)).toBe("mediux");
    expect(assets.activeArtSources).not.toContain("mediux");

    assets.toggleArtSource("mediux");
    expect(assets.activeArtSources).toContain("mediux");

    localStorage.setItem("assetsPopup_selectedArtSources", '["mediux"]');
    const off = form({ mediux: false });
    off.toggleArtSource("mediux");
    expect(off.config.selectedArtSources).toContain("mediux");
    expect(off.activeArtSources).toEqual(["current_selection"]);
  });

  it("always runs Current selection, even from a selection stored without it", () => {
    localStorage.setItem("assetsPopup_selectedThemeSources", '["youtube_search"]');
    const assets = form();

    assets.toggleArtSource("current_selection");
    assets.toggleThemeSource("current_selection");

    expect(assets.activeArtSources).toContain("current_selection");
    expect(assets.activeThemeSources).toEqual(["current_selection", "youtube_search"]);
  });

  it("selects every library, or the sidebar's items instead", () => {
    const assets = form();
    assets.toggleAll(true);
    expect(assets.selectedLibraries).toEqual(["1", "2"]);

    assets.config.useSidebarItems = true;
    showInSidebar({ current: { type: "show", itemIds: [5, 6] } });
    expect(assets.hasSelectedLibraries).toBe(true);
    expect(assets.hasShowLibraries).toBe(true);
    expect(assets.request()).toMatchObject({ library_ids: [], item_ids: [5, 6] });

    assets.toggleLibrary("1");
    expect(assets.config.useSidebarItems).toBe(false);
    expect(assets.selectedLibraries).toEqual(["1"]);
  });

  it("loads a saved schedule's options for editing", () => {
    const assets = form();
    const schedule = assetsSchedule({
      config: {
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
      },
    });

    assets.applySchedule(schedule);

    expect(assets.config).toMatchObject({
      selectedLibraries: ["2"],
      includeUnmonitored: true,
      skipRecentVal: 3,
      skipRecentUnit: "days",
      enableArt: true,
      enableThemes: false,
      artTypes: ["background"],
      // A source the schedule leaves out sits below Current selection.
      artSourceOrder: ["local_art_matching", "mediux", "current_selection", "overturedb"],
      selectedArtSources: ["local_art_matching", "current_selection"],
      threshold: 4,
      scheduleCronExpression: "0 4 * * *",
    });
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
    expect(assets.canRun).toBe(true);
    expect(assets.request()).toMatchObject({
      library_ids: [],
      collection_ids: [12, 34],
      art: { art_types: ["poster"] },
    });
    expect(assets.request().item_ids).toBeUndefined();
    assets.config.enableThemes = false;
    expect(assets.canRun).toBe(true);
    showInSidebar({ listedCollections: null });
  });

  it("runs libraries and every collection, or the chosen groups, together", () => {
    const assets = form();
    assets.toggleLibrary("1");
    assets.chooseCollections(chooseEveryCollection(true));
    assets.config.artTypes = ["poster", "season_poster"];

    expect(assets.canRun).toBe(true);
    expect(assets.request()).toMatchObject({
      library_ids: ["1"],
      all_collections: true,
      // A movie library has no seasons, and collections have none either.
      art: { art_types: ["poster"] },
    });

    assets.chooseCollections({ all: false, groups: ["Sagas"], ids: [] });
    expect(assets.request()).toMatchObject({ collection_groups: ["Sagas"] });
    expect(assets.request()).not.toHaveProperty("all_collections");
    expect(assets.request().themes).not.toHaveProperty("include_collections");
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
    assets.applySchedule(
      assetsSchedule({
        config: {
          ...assetsSchedule().config,
          library_ids: [],
          collection_groups: ["Studios", "gone"],
        },
      }),
    );

    expect(assets.collectionChoice).toEqual({ all: false, groups: ["Studios"], ids: [] });
  });
  it("runs collections chosen one by one beside the chosen groups and libraries", () => {
    const assets = form();
    assets.toggleLibrary("1");
    assets.config.artTypes = ["poster"];
    // A collection a chosen group covers is not sent apart from it.
    assets.chooseCollections({ all: false, groups: ["Sagas"], ids: [7, 8] });

    expect(assets.request()).toMatchObject({
      library_ids: ["1"],
      collection_groups: ["Sagas"],
      collection_ids: [8],
    });

    assets.chooseCollections(chooseEveryCollection(true));
    expect(assets.request()).not.toHaveProperty("collection_ids");

    assets.chooseCollections(chooseEveryCollection(false));
    expect(assets.collectionsChosen).toBe(false);
  });

  it("chooses sources and their order", () => {
    const assets = form();
    assets.config.enableArt = false;
    assets.config.enableThemes = false;
    assets.toggleLibrary("1");
    expect(assets.blocker).toBe("Turn on Art or Themes");
    const art = assets.config.selectedArtSources.includes("overturedb");
    assets.toggleArtSource("overturedb");
    expect(assets.config.selectedArtSources.includes("overturedb")).toBe(!art);
    const theme = assets.config.selectedThemeSources.includes("youtube_search");
    assets.toggleThemeSource("youtube_search");
    expect(assets.config.selectedThemeSources.includes("youtube_search")).toBe(!theme);
    assets.moveArtSource("overturedb", "current_selection");
    expect(assets.config.artSourceOrder.indexOf("overturedb")).toBeLessThan(
      assets.config.artSourceOrder.indexOf("current_selection"),
    );
    assets.moveThemeSource("youtube_search", "current_selection");
    expect(assets.config.themeSourceOrder[0]).toBe("youtube_search");
  });

  it("asks for no titles while the sidebar lists none", () => {
    const assets = form();
    assets.config.useSidebarItems = true;
    expect(assets.request()).toMatchObject({ library_ids: [], item_ids: [] });
  });

  it("edits a schedule that runs only themes", () => {
    const assets = form();
    const saved = assetsSchedule();
    const { artSourceOrder } = assets.config;
    assets.applySchedule({
      ...saved,
      config: {
        ...saved.config,
        art: null,
        themes: { source_order: ["youtube_search", "current_selection"] },
      },
    });
    expect(assets.config.enableArt).toBe(false);
    expect(assets.config.enableThemes).toBe(true);
    expect(assets.config.artSourceOrder).toEqual(artSourceOrder);
    expect(assets.config.selectedThemeSources).toEqual(["youtube_search", "current_selection"]);
  });
});
