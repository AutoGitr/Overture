import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { AppSettingsRead } from "../../../generated/rest/types.gen";
import {
  AUTO_ADVANCE_DELAY_MS,
  advance,
  beginAutoAdvance,
  openStored,
  preloadNext,
} from "../../../lib/features/autoAdvance";
import { queryClient } from "../../../lib/rest/queryClient";
import {
  goToCatalogEntry,
  goToCollection,
  goToItem,
  navigate,
  route,
} from "../../../lib/router/routes";
import { settingsState } from "../../../lib/stores/settingsState.svelte";
import { sidebarState, type AdvanceRecord } from "../../../lib/stores/sidebarState.svelte";
import type { Slot } from "../../../lib/utils/artTypes";
import { appSettings, mediaItem } from "../../helpers/fixtures";
import { showInSidebar } from "../../helpers/sidebar";

const TITLE_SLOTS: Slot[] = ["poster", "background", "theme"];

/** What auto-advance opened, as "key slot". */
let opened: string[] = [];

/** A row that notes being opened; *done* names its complete slots. */
function row(key: string, done: Slot[] = [], slots = TITLE_SLOTS): AdvanceRecord {
  return {
    key,
    slots: slots.map((slot) => ({ slot, complete: done.includes(slot) })),
    open(slot) {
      opened.push(`${key} ${slot}`);
    },
  };
}

function configure(settings: Partial<AppSettingsRead> = {}) {
  settingsState.load(
    appSettings({
      workflow: "art_and_themes",
      auto_advance: "slots_and_items",
      auto_advance_skip_completed: false,
      ...settings,
    }),
  );
}

/** Save *slot* of *page*, wait out the delay and return what opened. */
async function save(slot: Slot, page: AdvanceRecord, context = beginAutoAdvance()) {
  await advance(context, slot, () => page);
  await vi.advanceTimersByTimeAsync(AUTO_ADVANCE_DELAY_MS);
  return opened;
}

beforeEach(async () => {
  opened = [];
  queryClient.clear();
  configure();
  await navigate("/movies/:itemSlug", { params: { itemSlug: "1-first" }, replace: true });
  vi.useFakeTimers();
});

afterEach(() => {
  sidebarState.listed = null;
  sidebarState.searched = null;
  settingsState.reset();
});

describe("the next slot", () => {
  const show: Slot[] = ["poster", "background", "season:1", "season:2", "theme"];

  it.each<[string, Partial<AppSettingsRead>, Slot, Slot[], string[]]>([
    ["the next slot", {}, "poster", [], ["item:1 background"]],
    ["each season in turn", {}, "season:1", [], ["item:1 season:2"]],
    ["the theme after the art", {}, "season:2", [], ["item:1 theme"]],
    ["a complete slot too", {}, "poster", ["background"], ["item:1 background"]],
    [
      "the next incomplete slot when complete ones are skipped",
      { auto_advance_skip_completed: true },
      "poster",
      ["background", "season:1"],
      ["item:1 season:2"],
    ],
    ["the next row after the last slot", {}, "theme", [], ["item:2 poster"]],
    [
      "the next row after the last art of an art workflow",
      { workflow: "art" },
      "season:2",
      [],
      ["item:2 poster"],
    ],
    [
      "the next row's theme in a themes workflow",
      { workflow: "themes" },
      "theme",
      [],
      ["item:2 theme"],
    ],
    ["nothing for art in a themes workflow", { workflow: "themes" }, "poster", [], []],
    [
      "the next slot when only slots advance",
      { auto_advance: "slots" },
      "poster",
      [],
      ["item:1 background"],
    ],
    [
      "nothing after the last slot when only slots advance",
      { auto_advance: "slots" },
      "theme",
      [],
      [],
    ],
    ["nothing when auto-advance is off", { auto_advance: "off" }, "poster", [], []],
    ["nothing after a slot the page does not have", {}, "season:9", [], []],
  ])("is %s", async (_, settings, slot, done, expected) => {
    configure(settings);
    showInSidebar({ records: [row("item:1"), row("item:2")] });
    expect(await save(slot, row("item:1", done, show))).toEqual(expected);
  });
});

describe("the next row", () => {
  it("opens at its first incomplete slot, passing over complete rows", async () => {
    configure({ auto_advance_skip_completed: true });
    showInSidebar({
      records: [row("item:1"), row("item:2", TITLE_SLOTS), row("item:3", ["poster"])],
    });
    expect(await save("theme", row("item:1"))).toEqual(["item:3 background"]);
  });

  it("is none after the last row, or a row the sidebar does not list", async () => {
    showInSidebar({ records: [row("item:2"), row("item:1")] });
    expect(await save("theme", row("item:1"))).toEqual([]);
    expect(await save("theme", row("item:5"))).toEqual([]);
  });

  it("is the TMDB search's while the sidebar shows one", async () => {
    showInSidebar({ records: [row("item:1"), row("item:2")] });
    sidebarState.search({ records: [row("item:1"), row("tmdb:movie:3")] });
    expect(await save("theme", row("item:1"))).toEqual(["tmdb:movie:3 poster"]);
  });
});

describe("the walk through the sidebar", () => {
  const [first, second, third] = [row("item:1"), row("item:2"), row("item:3")];

  // Sorted by poster shape: saving a poster makes it the right shape, which
  // moves the title to the end of the list the user is working through.
  it("keeps the order the title was reached in across its selections and the next title's", async () => {
    showInSidebar({ records: [first, second, third] });
    await save("poster", first);
    showInSidebar({ records: [third, second, first] });

    expect(await save("theme", first)).toEqual(["item:1 background", "item:2 poster"]);
    await goToItem(mediaItem({ id: 2, title: "Second" }));
    expect((await save("theme", second)).at(-1)).toBe("item:3 poster");
  });

  it("starts again from the list shown when a title is opened by hand", async () => {
    showInSidebar({ records: [first, second, third] });
    beginAutoAdvance();
    await goToItem(mediaItem({ id: 3, title: "Third" }));
    showInSidebar({ records: [third, second, first] });

    expect(await save("theme", third)).toEqual(["item:2 poster"]);
  });

  it("starts again when the sidebar's sort or filters change", async () => {
    showInSidebar({ records: [first, second, third] });
    beginAutoAdvance();
    showInSidebar({ view: "another sort", records: [first, third] });

    expect(await save("theme", first)).toEqual(["item:3 poster"]);
  });

  it("knows the row each kind of page opens", async () => {
    const pages: [string, () => unknown][] = [
      ["item:1", async () => goToItem({ id: 1, title: "A", media_type: "show" })],
      ["tmdb:show:603", async () => goToItem({ tmdb_id: 603, title: "A", media_type: "show" })],
      ["collection:4", () => goToCollection({ id: 4, title: "A" })],
      [
        "catalog:movie:tmdb-1",
        () => goToCatalogEntry({ media_type: "movie", entry_key: "tmdb-1" }),
      ],
    ];
    for (const [key, open] of pages) {
      const left = route.pathname;
      open();
      await vi.waitFor(() => expect(route.pathname).not.toBe(left));
      expect(beginAutoAdvance().walk.key).toBe(key);
    }
    await navigate("/movies");
    expect(beginAutoAdvance().walk.key).toBeNull();
  });
});

describe("a selection the user has moved on from", () => {
  it("shows for a moment before advancing", async () => {
    await advance(beginAutoAdvance(), "poster", () => row("item:1"));
    await vi.advanceTimersByTimeAsync(AUTO_ADVANCE_DELAY_MS - 1);
    expect(opened).toEqual([]);
    await vi.advanceTimersByTimeAsync(1);
    expect(opened).toEqual(["item:1 background"]);
  });

  it("stays where the user went while it was saved, though its page is still loading", async () => {
    const context = beginAutoAdvance();
    void navigate("/movies");
    expect(await save("poster", row("item:1"), context)).toEqual([]);
  });

  it("stays where the user went while it showed", async () => {
    await advance(beginAutoAdvance(), "poster", () => row("item:1"));
    void navigate("/movies");
    await vi.advanceTimersByTimeAsync(AUTO_ADVANCE_DELAY_MS);
    expect(opened).toEqual([]);
  });

  it("gives way to a newer selection", async () => {
    const older = beginAutoAdvance();
    const newer = beginAutoAdvance();
    await advance(newer, "poster", () => row("item:1"));
    expect(await save("background", row("item:1"), older)).toEqual(["item:1 background"]);
  });

  it("stops an advance that waits when the next selection begins", async () => {
    await advance(beginAutoAdvance(), "poster", () => row("item:1"));
    beginAutoAdvance();
    await vi.advanceTimersByTimeAsync(AUTO_ADVANCE_DELAY_MS);
    expect(opened).toEqual([]);
  });

  it("stays when the page's slots cannot be read, and does not read them when off", async () => {
    const page = vi.fn<() => null>(() => null);
    await advance(beginAutoAdvance(), "poster", page);
    configure({ auto_advance: "off" });
    await advance(beginAutoAdvance(), "poster", page);
    await vi.advanceTimersByTimeAsync(AUTO_ADVANCE_DELAY_MS);
    expect(page).toHaveBeenCalledOnce();
    expect(opened).toEqual([]);
  });
});

describe("the first selection on a TMDB title", () => {
  const stored = mediaItem({ id: 7, tmdb_id: 603, title: "The Matrix" });
  let before: number;

  beforeEach(async () => {
    vi.useRealTimers();
    await navigate("/shows");
    await goToItem({ tmdb_id: 603, title: "The Matrix", media_type: "movie" });
    before = history.length;
    showInSidebar({ records: [row("tmdb:movie:603"), row("item:9")] });
  });

  it("shows the stored item in the title's place, on the same slot", async () => {
    configure({ auto_advance: "off" });
    await openStored(beginAutoAdvance(), stored, "theme");
    await vi.waitFor(() => expect(location.pathname).toBe("/movies/7-the-matrix/themes"));
    expect(history).toHaveLength(before);
  });

  it("advances without leaving the TMDB page in the history", async () => {
    await openStored(beginAutoAdvance(), stored, "poster");
    await vi.waitFor(() => expect(route.pathname).toBe("/movies/7-the-matrix/art/background"));
    expect(history).toHaveLength(before + 1);
    history.back();
    await vi.waitFor(() => expect(location.pathname).toBe("/movies/7-the-matrix/art/poster"));
  });

  it("goes on through the results the title was one of", async () => {
    await openStored(beginAutoAdvance(), stored, "theme");
    await vi.waitFor(() => expect(opened).toEqual(["item:9 poster"]));
  });

  it("keeps the order the title was reached in for the item's later selections", async () => {
    configure({ auto_advance_skip_completed: true });
    const page = row("item:7");
    showInSidebar({ records: [row("tmdb:movie:603"), row("item:9"), row("item:8")] });
    await openStored(beginAutoAdvance(), stored, "poster");
    await vi.waitFor(() => expect(route.pathname).toBe("/movies/7-the-matrix/art/background"));
    showInSidebar({ records: [row("item:8"), row("item:7"), row("item:8")] });
    await advance(beginAutoAdvance(), "theme", () => page);
    await vi.waitFor(() => expect(opened).toEqual(["item:9 poster"]));
  });

  it("leaves the user where they went meanwhile", async () => {
    const context = beginAutoAdvance();
    await navigate("/shows");
    await openStored(context, stored, "poster");
    expect(location.pathname).toBe("/shows");
  });
});

describe("preloading what auto-advance opens next", () => {
  it("asks the next row for the slot it would open, in the order being walked", () => {
    const preload = vi.fn<(slot: Slot) => void>();
    const next = { ...row("item:2", ["poster"]), preload };
    showInSidebar({ records: [row("item:1"), next] });
    preloadNext();
    configure({ auto_advance_skip_completed: true });
    beginAutoAdvance();
    showInSidebar({ records: [next, row("item:1")] });
    preloadNext();
    expect(preload.mock.calls).toEqual([["poster"], ["background"]]);
  });

  it("prepares nothing without a next row to open, or a row with nothing to prepare", () => {
    const preload = vi.fn<(slot: Slot) => void>();
    showInSidebar({ records: [row("item:1"), row("item:2")] });
    preloadNext();
    showInSidebar({ records: [{ ...row("item:1"), preload }] });
    preloadNext();
    configure({ auto_advance: "slots" });
    showInSidebar({ records: [row("item:1"), { ...row("item:2"), preload }] });
    preloadNext();
    expect(preload).not.toHaveBeenCalled();
  });
});
