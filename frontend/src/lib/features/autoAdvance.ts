import { getSeasonsOptions } from "../../generated/rest/@tanstack/svelte-query.gen";
import type {
  AppSettingsRead,
  ArtType,
  MediaItemRead,
  MediaItemSummary,
  SeasonRead,
} from "../../generated/rest/types.gen";
import { findCachedLibraryItem } from "../rest/cache";
import { queryClient } from "../rest/queryClient";
import {
  goToItemArt,
  goToItemThemes,
  goToItemView,
  goToSeason,
  navigationCount,
  route,
  routeScope,
  routedCatalogEntry,
  routedCollectionId,
  routedItem,
  routedItemId,
  routedItemView,
} from "../router/routes";
import { settingsState } from "../stores/settingsState.svelte";
import {
  advanceOrder,
  advanceRecords,
  sidebarState,
  type AdvanceEntry,
  type AdvanceWalk,
} from "../stores/sidebarState.svelte";
import { itemDetailImageUrls, type MediaItemLike } from "../rest/artDisplay";
import { preloadImages } from "../utils/sidebar/imagePreload";
import { prefetchItemPage, type ItemLanding } from "./itemPrefetch";

export type AutoAdvanceSettings = Pick<
  AppSettingsRead,
  "workflow" | "auto_advance" | "auto_advance_skip_completed"
>;

export type NavigationTarget =
  | { type: "art"; subtab: "poster" | "background" }
  | { type: "season"; season: SeasonRead }
  | { type: "theme" }
  | { type: "next_item" }
  | null;

/**
 * Determine the next navigation target after selecting an artwork candidate.
 */
export function computeNextArtworkTarget(options: {
  item: MediaItemRead;
  artType: ArtType;
  seasonId: number | null;
  seasons: SeasonRead[];
  settings: AutoAdvanceSettings;
}): NavigationTarget {
  const { item, artType, seasonId, seasons, settings } = options;

  if (settings.auto_advance === "off" || settings.workflow === "themes") return null;

  if (
    artType === "poster" &&
    (!settings.auto_advance_skip_completed || item.assets.background.status !== "complete")
  ) {
    return { type: "art", subtab: "background" };
  }

  let remainingSeasons =
    item.media_type === "show" ? seasons.toSorted((a, b) => a.season_num - b.season_num) : [];
  if (artType === "season_poster") {
    const index = remainingSeasons.findIndex((season) => season.id === seasonId);
    if (index === -1) return null;
    remainingSeasons = remainingSeasons.slice(index + 1);
  }
  const nextSeason = remainingSeasons.find(
    (season) => !settings.auto_advance_skip_completed || season.poster.status !== "complete",
  );
  if (nextSeason) {
    return { type: "season", season: nextSeason };
  }

  if (
    settings.workflow === "art_and_themes" &&
    (!settings.auto_advance_skip_completed || item.assets.theme.status !== "complete")
  ) {
    return { type: "theme" };
  }
  return settings.auto_advance === "slots_and_items" ? { type: "next_item" } : null;
}

/** The first selection of a TMDB title: an artwork slot, or its theme. */
export type FirstSelection = { artType: ArtType; seasonNum: number | null } | { theme: true };

/**
 * Determine the next navigation target after selecting a theme song.
 */
export function computeNextThemeTarget(settings: AutoAdvanceSettings): NavigationTarget {
  // The theme is an item's last slot, so only the item mode moves on from it.
  return settings.auto_advance === "slots_and_items" && settings.workflow !== "art"
    ? { type: "next_item" }
    : null;
}

function executeAutoAdvanceTarget(
  target: NavigationTarget,
  currentItem: MediaItemLike,
  settings: AutoAdvanceSettings,
  order: readonly AdvanceEntry[],
): void {
  if (!target) return;
  switch (target.type) {
    case "art": {
      goToItemArt(currentItem, { subtab: target.subtab });
      break;
    }
    case "season": {
      goToSeason(currentItem, target.season);
      break;
    }
    case "theme": {
      goToItemThemes(currentItem);
      break;
    }
    case "next_item": {
      advanceToNextItem(currentItem, settings, order);
      break;
    }
  }
}

/** Whether a sidebar row is the item, including as the TMDB title it was stored from. */
function isEntryFor(entry: AdvanceEntry, item: MediaItemLike): boolean {
  return entry.kind === "item"
    ? entry.id === item.id
    : entry.tmdb_id === item.tmdb_id && entry.media_type === item.media_type;
}

/** The entry auto-advance moves on to from *currentItem*, with its cached item if stored. */
function nextAdvanceEntry(
  currentItem: MediaItemLike,
  settings: AutoAdvanceSettings,
  order: readonly AdvanceEntry[],
): { entry: AdvanceEntry; candidate: MediaItemSummary | undefined } | null {
  const currentIdx = order.findIndex((entry) => isEntryFor(entry, currentItem));
  if (currentIdx === -1) return null;

  const themesOnly = settings.workflow === "themes";
  const following = order.slice(currentIdx + 1);
  for (const entry of following) {
    // A TMDB title not yet stored has nothing chosen, so it is never complete.
    if (entry.kind === "tmdb") return { entry, candidate: undefined };
    const candidate = findCachedLibraryItem(entry.id);
    if (candidate && settings.auto_advance_skip_completed) {
      const themeComplete = candidate.assets.theme.status === "complete";
      const complete = themesOnly
        ? themeComplete
        : candidate.art_status === "complete" && (settings.workflow === "art" || themeComplete);
      if (complete) continue;
    }
    return { entry, candidate };
  }
  return null;
}

/**
 * The tab auto-advance opens *candidate* on: its first slot still to choose,
 * or its poster when that is unknown or nothing is skipped.
 */
function nextItemLanding(
  candidate: MediaItemSummary | undefined,
  settings: AutoAdvanceSettings,
): ItemLanding {
  if (settings.workflow === "themes") return "themes";
  if (
    !candidate ||
    !settings.auto_advance_skip_completed ||
    candidate.assets.poster.status !== "complete"
  ) {
    return "poster";
  }
  if (candidate.assets.background.status !== "complete") return "background";
  if (candidate.media_type === "show" && candidate.season_posters_status !== "complete") {
    return "seasons";
  }
  return settings.workflow === "art_and_themes" ? "themes" : "poster";
}

/**
 * Fetch the page of the item auto-advance would open next, its images and
 * the candidates of the tab it lands on, so it shows at once when it does.
 */
export function preloadNextItem(currentItem: MediaItemLike, settings: AutoAdvanceSettings): void {
  if (settings.auto_advance !== "slots_and_items") return;
  const next = nextAdvanceEntry(currentItem, settings, ongoingWalk()?.items ?? advanceOrder());
  if (next?.entry.kind !== "item") return;
  prefetchItemPage(next.entry.id, nextItemLanding(next.candidate, settings));
  if (next.candidate) {
    preloadImages(itemDetailImageUrls(next.candidate, settingsState.show_background_image), "next");
  }
}

/** Use the list from selection time: saving can remove or reorder a filtered row. */
export function advanceToNextItem(
  currentItem: MediaItemLike,
  settings: AutoAdvanceSettings,
  order: readonly AdvanceEntry[] = advanceOrder(),
): boolean {
  const next = nextAdvanceEntry(currentItem, settings, order);
  if (!next) return false;
  const { entry, candidate } = next;
  continueWalk(entryKey(entry));
  const landing = nextItemLanding(candidate, settings);
  const nextItem =
    entry.kind === "tmdb"
      ? entry
      : (candidate ?? { id: entry.id, title: "", media_type: currentItem.media_type });
  if (landing === "themes") goToItemThemes(nextItem);
  else goToItemArt(nextItem, { subtab: landing });
  return true;
}

export function collectionKey(id: number): string {
  return `collection:${id}`;
}

export function catalogKey(target: { media_type: string; entry_key: string }): string {
  return `catalog:${target.media_type}:${target.entry_key}`;
}

function entryKey(entry: AdvanceEntry): string {
  return entry.kind === "item" ? `item:${entry.id}` : `tmdb:${entry.media_type}:${entry.tmdb_id}`;
}

/** The row the URL opens, keyed as its sidebar entry or record is. */
function routedKey(): string | null {
  const item = routedItem();
  if (item) {
    return item.kind === "item" ? `item:${item.id}` : `tmdb:${routeScope().tab}:${item.tmdbId}`;
  }
  const collectionId = routedCollectionId();
  if (collectionId !== null) return collectionKey(collectionId);
  const entry = routedCatalogEntry();
  return entry ? catalogKey(entry) : null;
}

/** The walk that reached the open row in the sidebar's current view, if any. */
function ongoingWalk(): AdvanceWalk | null {
  const walk = sidebarState.walk;
  return walk?.key === routedKey() && walk.view === sidebarState.view ? walk : null;
}

/** The records the ongoing walk or current sidebar view visits. */
export function walkRecords(): AdvanceWalk["records"] {
  return ongoingWalk()?.records ?? advanceRecords();
}

/**
 * The rows the sidebar showed when the walk reached the open row. A selection
 * can change what the list sorts or filters by, such as a poster's shape, and
 * move the row it was made on; the walk keeps the order the user was going
 * through. It starts again from the live list when the user opens another row
 * or changes the sidebar's view.
 */
function currentWalk(): AdvanceWalk {
  const walk = ongoingWalk();
  if (walk) return walk;
  const started: AdvanceWalk = {
    key: routedKey(),
    view: sidebarState.view,
    items: [...advanceOrder()],
    records: [...advanceRecords()],
  };
  sidebarState.walk = started;
  return started;
}

/** Auto-advance opened the row at *key*, so the walk goes on from it. */
export function continueWalk(key: string): void {
  if (sidebarState.walk) sidebarState.walk.key = key;
}

/** How long a saved selection shows before auto-advance moves on. */
export const AUTO_ADVANCE_DELAY_MS = 300;

let pendingAdvanceTimer: ReturnType<typeof setTimeout> | null = null;
let advanceGeneration = 0;

export type AutoAdvanceContext = {
  generation: number;
  itemId: number | null;
  navigations: number;
  pathname: string;
  order: readonly AdvanceEntry[];
  records: AdvanceWalk["records"];
};

export function cancelPendingAutoAdvance(): void {
  advanceGeneration++;
  if (pendingAdvanceTimer !== null) clearTimeout(pendingAdvanceTimer);
  pendingAdvanceTimer = null;
}

/** Capture before the request so late responses cannot replace a newer selection. */
export function beginAutoAdvance(): AutoAdvanceContext {
  cancelPendingAutoAdvance();
  const { items, records } = currentWalk();
  return {
    generation: advanceGeneration,
    itemId: routedItemId(),
    navigations: navigationCount(),
    pathname: route.pathname,
    order: items,
    records,
  };
}

/** Whether nothing was selected since, and the user stays where the selection was made. */
export function isCurrent(context: AutoAdvanceContext): boolean {
  return (
    context.generation === advanceGeneration &&
    context.navigations === navigationCount() &&
    context.pathname === route.pathname
  );
}

export function scheduleAutoAdvance(
  action: () => void,
  context: AutoAdvanceContext,
  delayMs: number,
): void {
  if (!isCurrent(context)) return;
  if (pendingAdvanceTimer !== null) clearTimeout(pendingAdvanceTimer);
  const advance = () => {
    pendingAdvanceTimer = null;
    if (isCurrent(context)) action();
  };
  if (delayMs <= 0) advance();
  else pendingAdvanceTimer = setTimeout(advance, delayMs);
}

export async function handleArtworkSelectionAdvance(options: {
  item: MediaItemRead;
  artType: ArtType;
  seasonId: number | null;
  context: AutoAdvanceContext;
}): Promise<void> {
  const { item, context } = options;
  if (!isCurrent(context) || item.id !== context.itemId) return;
  // A snapshot: loading settings replaces the object rather than changing it.
  const settings = settingsState.current;
  if (settings.auto_advance === "off" || settings.workflow === "themes") return;

  // An unfulfilled seasons query is not an empty show. Wait before resolving its
  // next slot, and stay put when they cannot be read: the choice is saved.
  const seasons =
    item.media_type === "show"
      ? await queryClient.query(getSeasonsOptions({ path: { item_id: item.id } })).catch(() => null)
      : [];
  if (seasons === null) return;
  const target = computeNextArtworkTarget({ ...options, seasons, settings });
  if (target) {
    scheduleAutoAdvance(
      () => executeAutoAdvanceTarget(target, item, settings, context.order),
      context,
      AUTO_ADVANCE_DELAY_MS,
    );
  }
}

export function handleThemeSelectionAdvance(
  item: MediaItemRead,
  context: AutoAdvanceContext,
): void {
  if (!isCurrent(context) || item.id !== context.itemId) return;
  // A snapshot: loading settings replaces the object rather than changing it.
  const settings = settingsState.current;
  const target = computeNextThemeTarget(settings);
  if (target) {
    scheduleAutoAdvance(
      () => executeAutoAdvanceTarget(target, item, settings, context.order),
      context,
      AUTO_ADVANCE_DELAY_MS,
    );
  }
}

/** Where auto-advance goes after the first selection of a TMDB title. */
async function firstSelectionTarget(
  item: MediaItemRead,
  selection: FirstSelection,
  settings: AutoAdvanceSettings,
): Promise<NavigationTarget> {
  if ("theme" in selection) return computeNextThemeTarget(settings);
  if (settings.auto_advance === "off" || settings.workflow === "themes") return null;
  const seasons =
    item.media_type === "show"
      ? await queryClient.query(getSeasonsOptions({ path: { item_id: item.id } }))
      : [];
  return computeNextArtworkTarget({
    item,
    artType: selection.artType,
    seasonId: seasons.find((season) => season.season_num === selection.seasonNum)?.id ?? null,
    seasons,
    settings,
  });
}

/**
 * Leave a TMDB title for the item its first selection stored, then advance as
 * after any other selection: same settings, targets, delay and next item.
 *
 * The item replaces the title's history entry, so Back never returns to the
 * TMDB page of a title Overture has stored; the advance then adds an entry as
 * usual. Without a target the item opens at once in the same view.
 */
export async function handleFirstSelectionAdvance(
  item: MediaItemRead,
  selection: FirstSelection,
  context: AutoAdvanceContext,
): Promise<void> {
  // A snapshot: loading settings replaces the object rather than changing it.
  const settings = settingsState.current;
  // A failed season lookup costs only the advance, never the switch to the item.
  const target = await firstSelectionTarget(item, selection, settings).catch(() => null);
  scheduleAutoAdvance(
    () => {
      continueWalk(`item:${item.id}`);
      goToItemView(item, routedItemView(), { replace: true });
      executeAutoAdvanceTarget(target, item, settings, context.order);
    },
    context,
    target ? AUTO_ADVANCE_DELAY_MS : 0,
  );
}
