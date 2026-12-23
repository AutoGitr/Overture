import { toLibrarySummary } from "../../../lib/rest/mediaItemSummary";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { listItemsOptions } from "../../../generated/rest/@tanstack/svelte-query.gen";
import { queryClient } from "../../../lib/rest/queryClient";
import {
  goToItemArt,
  goToItemThemes,
  goToSeason,
  route,
  goToItemView,
} from "../../../lib/router/routes";
import { settingsState } from "../../../lib/stores/settingsState.svelte";
import { sidebarState } from "../../../lib/stores/sidebarState.svelte";
import {
  advanceToNextItem,
  beginAutoAdvance,
  cancelPendingAutoAdvance,
  computeNextArtworkTarget,
  computeNextThemeTarget,
  handleArtworkSelectionAdvance,
  handleThemeSelectionAdvance,
  preloadNextItem,
  scheduleAutoAdvance,
  type AutoAdvanceSettings,
  handleFirstSelectionAdvance,
} from "../../../lib/features/autoAdvance";
import { appSettings, assetFile, mediaItem, season, withAsset } from "../../helpers/fixtures";
import { showInSidebar } from "../../helpers/sidebar";

const { preloadImages } = vi.hoisted(() => ({ preloadImages: vi.fn() }));
vi.mock("../../../lib/utils/sidebar/imagePreload", () => ({ preloadImages }));
const { prefetchItemPage } = vi.hoisted(() => ({ prefetchItemPage: vi.fn() }));
const { started } = vi.hoisted(() => ({ started: { navigations: 0 } }));
vi.mock("../../../lib/features/itemPrefetch", () => ({ prefetchItemPage }));

vi.mock("../../../lib/router/routes", () => {
  const shown = { pathname: "/movies/100-current/art/poster" };
  return {
    goToItemArt: vi.fn(),
    goToItemThemes: vi.fn(),
    goToItemView: vi.fn(),
    goToSeason: vi.fn(),
    routedItemView: () => ({ mode: "art", artSubTab: "poster", drillSeasonNum: null }),
    route: shown,
    navigationCount: () => started.navigations,
    routeScope: () => ({ source: "library", tab: "movie", mode: "items" }),
    routedItem: () => {
      const id = /^\/\w+\/(\d+)-/.exec(shown.pathname)?.[1];
      return id ? { kind: "item", id: Number(id) } : null;
    },
    routedItemId: () => Number(/^\/\w+\/(\d+)-/.exec(shown.pathname)?.[1]),
    routedCollectionId: () => null,
    routedCatalogEntry: () => null,
  };
});

const baseSettings: AutoAdvanceSettings = {
  workflow: "art_and_themes",
  auto_advance: "slots_and_items",
  auto_advance_skip_completed: false,
};
const current = mediaItem({ id: 100 });
// Completeness is reported by the backend, which owns the rules.
const complete = mediaItem({
  id: 200,
  art_status: "complete",
  assets: {
    poster: { status: "complete" },
    background: { status: "complete" },
    theme: { status: "complete" },
  },
});
const s1 = season({ id: 10, season_num: 1 });
const s2 = season({ id: 20, season_num: 2 });
const completedSeason = season({ ...s2, poster: { status: "complete" } });

function setLibrary(items: ReturnType<typeof mediaItem>[]) {
  queryClient.setQueryData(listItemsOptions().queryKey, {
    items: items.map(toLibrarySummary),
    total: items.length,
  });
  showInSidebar({
    current: { type: "movie", itemIds: [current.id, ...items.map((item) => item.id)] },
  });
}

beforeEach(() => {
  queryClient.clear();
  showInSidebar({ current: null });
  sidebarState.walk = null;
  sidebarState.listed = null;
  settingsState.load(appSettings(baseSettings));
  route.pathname = "/movies/100-current/art/poster";
});

afterEach(() => {
  cancelPendingAutoAdvance();
  settingsState.reset();
});

describe("artwork workflow", () => {
  const options = {
    item: current,
    artType: "poster" as const,
    seasonId: null,
    seasons: [],
    settings: baseSettings,
  };

  it("advances poster to background", () => {
    expect(computeNextArtworkTarget(options)).toEqual({ type: "art", subtab: "background" });
  });

  it("does not advance between slots when that option is disabled", () => {
    expect(
      computeNextArtworkTarget({
        ...options,
        settings: { ...baseSettings, auto_advance: "off" },
      }),
    ).toBeNull();
  });

  it.each([
    ["art", { type: "next_item" }],
    ["art_and_themes", { type: "theme" }],
    ["themes", null],
  ] as const)("finishes artwork according to the %s workflow", (workflow, target) => {
    expect(
      computeNextArtworkTarget({
        ...options,
        artType: "background",
        settings: { ...baseSettings, workflow },
      }),
    ).toEqual(target);
  });

  it("skips a complete background and theme", () => {
    expect(
      computeNextArtworkTarget({
        ...options,
        item: complete,
        settings: { ...baseSettings, auto_advance_skip_completed: true },
      }),
    ).toEqual({ type: "next_item" });
  });

  it("visits seasons in season order", () => {
    const specials = season({ id: 5, season_num: 0 });
    expect(
      computeNextArtworkTarget({
        ...options,
        item: mediaItem({ media_type: "show" }),
        artType: "background",
        seasons: [s2, specials, s1],
      }),
    ).toEqual({ type: "season", season: specials });
  });

  it("advances through seasons and then to Themes", () => {
    const showOptions = {
      ...options,
      item: mediaItem({ media_type: "show" }),
      artType: "season_poster" as const,
      seasons: [s1, s2],
    };
    expect(computeNextArtworkTarget({ ...showOptions, seasonId: s1.id })).toEqual({
      type: "season",
      season: s2,
    });
    expect(computeNextArtworkTarget({ ...showOptions, seasonId: s2.id })).toEqual({
      type: "theme",
    });
    expect(
      computeNextArtworkTarget({
        ...showOptions,
        seasonId: s2.id,
        settings: { ...baseSettings, auto_advance: "off" },
      }),
    ).toBeNull();
  });

  it("skips completed remaining seasons", () => {
    expect(
      computeNextArtworkTarget({
        ...options,
        item: mediaItem({ media_type: "show" }),
        artType: "season_poster",
        seasonId: s1.id,
        seasons: [s1, completedSeason],
        settings: { ...baseSettings, auto_advance_skip_completed: true },
      }),
    ).toEqual({ type: "theme" });
  });

  it("advances from Themes to the next item only in the item mode", () => {
    expect(computeNextThemeTarget(baseSettings)).toEqual({ type: "next_item" });
    expect(computeNextThemeTarget({ ...baseSettings, auto_advance: "slots" })).toBeNull();
    expect(computeNextThemeTarget({ ...baseSettings, auto_advance: "off" })).toBeNull();
  });

  it("stops after the item's last slot in the slots mode", () => {
    const slots = { ...baseSettings, auto_advance: "slots" as const };
    expect(computeNextArtworkTarget({ ...options, settings: slots })).toEqual({
      type: "art",
      subtab: "background",
    });
    expect(
      computeNextArtworkTarget({
        ...options,
        artType: "background",
        settings: { ...slots, workflow: "art" },
      }),
    ).toBeNull();
    expect(
      computeNextArtworkTarget({
        ...options,
        artType: "background",
        settings: { ...slots, workflow: "art_and_themes" },
      }),
    ).toEqual({ type: "theme" });
  });
});

describe("next item navigation", () => {
  it.each(["art", "art_and_themes", "themes"] as const)(
    "uses the %s workflow regardless of the current tab",
    (workflow) => {
      route.pathname = `/movies/100-current/${workflow === "themes" ? "art/poster" : "themes"}`;
      const next = mediaItem({ id: 200 });
      setLibrary([next]);
      advanceToNextItem(current, { ...baseSettings, workflow });
      if (workflow === "themes") {
        expect(goToItemThemes).toHaveBeenCalledExactlyOnceWith(toLibrarySummary(next));
      } else {
        expect(goToItemArt).toHaveBeenCalledExactlyOnceWith(toLibrarySummary(next), {
          subtab: "poster",
        });
      }
    },
  );

  it("skips complete art without requiring a theme in the art workflow", () => {
    const next = mediaItem({ id: 300 });
    setLibrary([withAsset(complete, "theme", { status: "partial" }), next]);
    advanceToNextItem(current, {
      ...baseSettings,
      workflow: "art",
      auto_advance_skip_completed: true,
    });
    expect(goToItemArt).toHaveBeenCalledExactlyOnceWith(toLibrarySummary(next), {
      subtab: "poster",
    });
    expect(goToItemThemes).not.toHaveBeenCalled();
  });

  it("stops at the end without wrapping", () => {
    showInSidebar({ current: { type: "movie", itemIds: [current.id] } });
    expect(advanceToNextItem(current, baseSettings)).toBe(false);
    expect(goToItemArt).not.toHaveBeenCalled();
  });

  it("skips complete cached items and lands on the first incomplete slot", () => {
    const next = {
      ...withAsset(complete, "background", { status: "missing" }),
      id: 300,
      art_status: "partial" as const,
    };
    setLibrary([complete, next]);
    expect(advanceToNextItem(current, { ...baseSettings, auto_advance_skip_completed: true })).toBe(
      true,
    );
    expect(goToItemArt).toHaveBeenCalledExactlyOnceWith(toLibrarySummary(next), {
      subtab: "background",
    });
  });

  it("opens Themes for an item whose art is complete", () => {
    const next = withAsset(complete, "theme", { status: "missing" });
    setLibrary([next]);
    advanceToNextItem(current, { ...baseSettings, auto_advance_skip_completed: true });
    expect(goToItemThemes).toHaveBeenCalledExactlyOnceWith(toLibrarySummary(next));
  });

  it("skips complete themes even if their artwork is missing", () => {
    route.pathname = "/movies/100-current/themes";
    const next = mediaItem({ id: 300 });
    setLibrary([mediaItem({ id: 200, assets: { theme: { status: "complete" } } }), next]);
    advanceToNextItem(current, {
      ...baseSettings,
      workflow: "themes",
      auto_advance_skip_completed: true,
    });
    expect(goToItemThemes).toHaveBeenCalledExactlyOnceWith(toLibrarySummary(next));
  });

  it.each(["cached", "uncached"])("preserves the themes workflow for %s items", (cache) => {
    route.pathname = "/movies/100-current/themes";
    const next = mediaItem({ id: 200 });
    if (cache === "cached") setLibrary([next]);
    else showInSidebar({ current: { type: "movie", itemIds: [100, 200] } });
    advanceToNextItem(current, { ...baseSettings, workflow: "themes" });
    expect(goToItemThemes).toHaveBeenCalledExactlyOnceWith(
      expect.objectContaining({ id: 200, media_type: "movie" }),
    );
  });

  it("uses the list captured before a save changes its filter/order", () => {
    vi.useFakeTimers();
    route.pathname = "/movies/100-current/themes";
    setLibrary([mediaItem({ id: 200 })]);
    const context = beginAutoAdvance();
    showInSidebar({ current: { type: "movie", itemIds: [200] } });
    settingsState.load(
      appSettings({
        ...baseSettings,
        workflow: "themes",
      }),
    );
    handleThemeSelectionAdvance(current, context);
    vi.advanceTimersByTime(300);
    expect(goToItemThemes).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ id: 200 }));
  });

  it("opens a show at its seasons once only they are left", () => {
    const next = {
      ...complete,
      media_type: "show" as const,
      season_posters_status: "missing" as const,
      art_status: "partial" as const,
    };
    setLibrary([next]);
    advanceToNextItem(current, { ...baseSettings, auto_advance_skip_completed: true });
    expect(goToItemArt).toHaveBeenCalledExactlyOnceWith(toLibrarySummary(next), {
      subtab: "seasons",
    });
  });

  it("opens art to improve at its poster when themes are not chosen", () => {
    const next = { ...complete, art_status: "partial" as const };
    setLibrary([next]);
    advanceToNextItem(current, {
      ...baseSettings,
      workflow: "art",
      auto_advance_skip_completed: true,
    });
    expect(goToItemArt).toHaveBeenCalledExactlyOnceWith(toLibrarySummary(next), {
      subtab: "poster",
    });
  });
});

describe("the walk through the sidebar", () => {
  // Sorted by poster shape: saving a poster makes it the right shape, which
  // moves the item to the end of the list the user is working through.
  it("keeps the order the item was reached in across its selections", () => {
    vi.useFakeTimers();
    setLibrary([mediaItem({ id: 200 }), mediaItem({ id: 300 })]);
    beginAutoAdvance();
    showInSidebar({ current: { type: "movie", itemIds: [200, 300, 100] } });

    handleThemeSelectionAdvance(current, beginAutoAdvance());
    vi.advanceTimersByTime(300);

    expect(goToItemArt).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ id: 200 }), {
      subtab: "poster",
    });
  });

  it("goes on from the item it advanced to in the same order", () => {
    setLibrary([mediaItem({ id: 200 }), mediaItem({ id: 300 })]);
    const first = beginAutoAdvance();
    expect(advanceToNextItem(current, baseSettings, first.order)).toBe(true);
    route.pathname = "/movies/200-next/art/poster";
    showInSidebar({ current: { type: "movie", itemIds: [300, 100, 200] } });

    expect(beginAutoAdvance().order).toEqual(first.order);
  });

  it("starts again from the list shown when the item was opened by hand", () => {
    setLibrary([mediaItem({ id: 200 }), mediaItem({ id: 300 })]);
    beginAutoAdvance();
    route.pathname = "/movies/300-other/art/poster";
    showInSidebar({ current: { type: "movie", itemIds: [300, 200] } });

    expect(beginAutoAdvance().order).toEqual([
      { kind: "item", id: 300 },
      { kind: "item", id: 200 },
    ]);
  });

  it("starts again when the sidebar's sort or filters change", () => {
    setLibrary([mediaItem({ id: 200 })]);
    beginAutoAdvance();
    showInSidebar({ view: "another sort" });
    showInSidebar({ current: { type: "movie", itemIds: [200, 100] } });

    expect(beginAutoAdvance().order).toEqual([
      { kind: "item", id: 200 },
      { kind: "item", id: 100 },
    ]);
  });

  it("starts on a page that opens no row of the sidebar", () => {
    route.pathname = "/settings";
    beginAutoAdvance();
    expect(sidebarState.walk?.key).toBeNull();
  });
});

describe("asynchronous navigation safety", () => {
  it("waits for the configured delay", () => {
    vi.useFakeTimers();
    const action = vi.fn<() => void>();
    scheduleAutoAdvance(action, beginAutoAdvance(), 300);
    vi.advanceTimersByTime(299);
    expect(action).not.toHaveBeenCalled();
    vi.advanceTimersByTime(1);
    expect(action).toHaveBeenCalledOnce();
  });

  it.each([0, 300])("ignores late responses after leaving the item (delay %s)", (delay) => {
    vi.useFakeTimers();
    const context = beginAutoAdvance();
    route.pathname = "/movies/200-next/art/poster";
    const action = vi.fn<() => void>();
    scheduleAutoAdvance(action, context, delay);
    vi.runAllTimers();
    expect(action).not.toHaveBeenCalled();
  });

  it("does not override a manual tab change on the same item", () => {
    vi.useFakeTimers();
    const action = vi.fn<() => void>();
    scheduleAutoAdvance(action, beginAutoAdvance(), 300);
    route.pathname = "/movies/100-current/themes";
    vi.runAllTimers();
    expect(action).not.toHaveBeenCalled();
  });

  it("does not override a navigation whose page is still loading", () => {
    vi.useFakeTimers();
    const action = vi.fn<() => void>();
    scheduleAutoAdvance(action, beginAutoAdvance(), 300);
    started.navigations++;
    vi.runAllTimers();
    expect(action).not.toHaveBeenCalled();
  });

  it("invalidates in-flight work even when the user returns to the original route", () => {
    const context = beginAutoAdvance();
    cancelPendingAutoAdvance();
    const action = vi.fn<() => void>();
    scheduleAutoAdvance(action, context, 0);
    expect(action).not.toHaveBeenCalled();
  });

  it("keeps a newer timer when an older response arrives", () => {
    vi.useFakeTimers();
    const oldContext = beginAutoAdvance();
    const currentAction = vi.fn<() => void>();
    scheduleAutoAdvance(currentAction, beginAutoAdvance(), 300);
    const oldAction = vi.fn<() => void>();
    scheduleAutoAdvance(oldAction, oldContext, 0);
    vi.advanceTimersByTime(300);
    expect(currentAction).toHaveBeenCalledOnce();
    expect(oldAction).not.toHaveBeenCalled();
  });

  it("waits for seasons instead of mistaking a pending query for no seasons", async () => {
    const show = mediaItem({ id: 100, media_type: "show" });
    vi.useFakeTimers();
    settingsState.load(appSettings(baseSettings));
    const { promise, resolve: resolveSeasons } =
      Promise.withResolvers<ReturnType<typeof season>[]>();
    vi.spyOn(queryClient, "query").mockImplementationOnce(async () => promise);
    const pending = handleArtworkSelectionAdvance({
      item: show,
      artType: "background",
      seasonId: null,
      context: beginAutoAdvance(),
    });
    expect(goToItemThemes).not.toHaveBeenCalled();
    resolveSeasons([s1]);
    await pending;
    vi.advanceTimersByTime(300);
    expect(goToSeason).toHaveBeenCalledExactlyOnceWith(show, s1);
  });

  it("stays on a show whose seasons cannot be read, without failing the save", async () => {
    const show = mediaItem({ id: 100, media_type: "show" });
    vi.useFakeTimers();
    settingsState.load(appSettings(baseSettings));
    vi.spyOn(queryClient, "query").mockRejectedValueOnce(new Error("Seasons failed"));

    await handleArtworkSelectionAdvance({
      item: show,
      artType: "background",
      seasonId: null,
      context: beginAutoAdvance(),
    });
    vi.advanceTimersByTime(300);

    expect(goToSeason).not.toHaveBeenCalled();
    expect(goToItemThemes).not.toHaveBeenCalled();
  });

  it("rechecks cancellation after the seasons request finishes", async () => {
    const show = mediaItem({ id: 100, media_type: "show" });
    vi.useFakeTimers();
    settingsState.load(appSettings(baseSettings));
    const { promise, resolve: resolveSeasons } =
      Promise.withResolvers<ReturnType<typeof season>[]>();
    vi.spyOn(queryClient, "query").mockImplementationOnce(async () => promise);
    const pending = handleArtworkSelectionAdvance({
      item: show,
      artType: "background",
      seasonId: null,
      context: beginAutoAdvance(),
    });
    cancelPendingAutoAdvance();
    resolveSeasons([s1]);
    await pending;
    vi.advanceTimersByTime(300);
    expect(goToSeason).not.toHaveBeenCalled();
  });

  it("runs only the last of two advances scheduled for one selection", () => {
    vi.useFakeTimers();
    const context = beginAutoAdvance();
    const first = vi.fn<() => void>();
    const last = vi.fn<() => void>();
    scheduleAutoAdvance(first, context, 300);
    scheduleAutoAdvance(last, context, 300);
    vi.runAllTimers();
    expect(first).not.toHaveBeenCalled();
    expect(last).toHaveBeenCalledOnce();
  });

  it("goes from the last artwork to the theme", async () => {
    vi.useFakeTimers();
    await handleArtworkSelectionAdvance({
      item: current,
      artType: "background",
      seasonId: null,
      context: beginAutoAdvance(),
    });
    vi.runAllTimers();
    expect(goToItemThemes).toHaveBeenCalledExactlyOnceWith(current);
  });

  it("stays after a selection, reading no seasons, while auto-advance is off", async () => {
    vi.useFakeTimers();
    settingsState.load(appSettings({ ...baseSettings, auto_advance: "off" }));
    const query = vi.spyOn(queryClient, "query");
    setLibrary([mediaItem({ id: 200 })]);
    await handleArtworkSelectionAdvance({
      item: mediaItem({ id: 100, media_type: "show" }),
      artType: "poster",
      seasonId: null,
      context: beginAutoAdvance(),
    });
    handleThemeSelectionAdvance(current, beginAutoAdvance());
    vi.runAllTimers();
    expect(query).not.toHaveBeenCalled();
    expect(goToItemArt).not.toHaveBeenCalled();
    expect(goToItemThemes).not.toHaveBeenCalled();
  });

  it("opens a title's stored item though its seasons cannot be read", async () => {
    const show = mediaItem({ id: 100, media_type: "show" });
    vi.spyOn(queryClient, "query").mockRejectedValueOnce(new Error("Seasons failed"));
    await handleFirstSelectionAdvance(
      show,
      { artType: "poster", seasonNum: null },
      beginAutoAdvance(),
    );
    expect(goToItemView).toHaveBeenCalledOnce();
    expect(goToItemArt).not.toHaveBeenCalled();
  });
});

describe("next item preloading", () => {
  it("fetches the detail images of the item auto-advance would open", () => {
    const next = mediaItem({
      id: 300,
      folder_path: "/movies/Next",
      assets: { poster: { file: assetFile("p3") }, background: { file: assetFile("b3") } },
    });
    setLibrary([complete, next]);
    settingsState.show_background_image = true;

    preloadNextItem(current, { ...baseSettings, auto_advance_skip_completed: true });

    expect(preloadImages).toHaveBeenCalledExactlyOnceWith(
      [
        "/api/library/items/300/local-image/poster?t=p3&size=display",
        "/api/library/items/300/local-image/background?t=b3&size=display",
      ],
      "next",
    );
  });

  it("fetches the next item's page on the tab auto-advance opens it on", () => {
    const next = mediaItem({ id: 300, assets: { poster: { status: "complete" } } });
    setLibrary([next]);

    preloadNextItem(current, { ...baseSettings, auto_advance_skip_completed: true });
    preloadNextItem(current, baseSettings);
    preloadNextItem(current, { ...baseSettings, workflow: "themes" });

    expect(prefetchItemPage.mock.calls).toEqual([
      [300, "background"],
      [300, "poster"],
      [300, "themes"],
    ]);
  });

  it("fetches nothing when auto-advance is off or there is no next item", () => {
    setLibrary([mediaItem({ id: 300 })]);
    preloadNextItem(current, { ...baseSettings, auto_advance: "off" });
    showInSidebar({ current: { type: "movie", itemIds: [current.id] } });
    preloadNextItem(current, baseSettings);

    expect(preloadImages).not.toHaveBeenCalled();
    expect(prefetchItemPage).not.toHaveBeenCalled();
  });

  it("prepares a listed item the app has not loaded, without its images", () => {
    showInSidebar({ current: { type: "movie", itemIds: [100, 200] } });
    preloadNextItem(current, { ...baseSettings, auto_advance_skip_completed: true });
    expect(prefetchItemPage).toHaveBeenCalledExactlyOnceWith(200, "poster");
    expect(preloadImages).not.toHaveBeenCalled();
  });
});
