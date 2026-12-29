import type { AppSettingsRead, MediaItemRead } from "../../generated/rest/types.gen";
import { upsertLibraryItem } from "../rest/cache";
import {
  navigationCount,
  replaceWithItem,
  routeScope,
  routedCatalogEntry,
  routedCollectionId,
  routedItem,
} from "../router/routes";
import { settingsState } from "../stores/settingsState.svelte";
import { sidebarState, type AdvanceRecord, type AdvanceWalk } from "../stores/sidebarState.svelte";
import type { Slot } from "../utils/artTypes";
import {
  catalogKey,
  collectionKey,
  itemKey,
  itemPageRecord,
  itemRecord,
  tmdbKey,
} from "./advanceRecords";

/** How long a saved selection shows before auto-advance moves on. */
export const AUTO_ADVANCE_DELAY_MS = 300;

/** Where a selection was made, and the rows auto-advance goes on through from there. */
export type AdvanceContext = {
  walk: AdvanceWalk;
  navigations: number;
};

let latest: AdvanceContext | null = null;

/** The first of *slots* the settings go through, passing over complete ones when they say so. */
function firstSlot(slots: AdvanceRecord["slots"], settings: AppSettingsRead): Slot | null {
  const next = slots.find(
    ({ slot, complete }) =>
      inWorkflow(slot, settings) && !(settings.auto_advance_skip_completed && complete),
  );
  return next?.slot ?? null;
}

function inWorkflow(slot: Slot, { workflow }: AppSettingsRead): boolean {
  return workflow !== (slot === "theme" ? "art" : "themes");
}

/** The row after *key* with a slot to open, and that slot. */
function nextRow(
  records: readonly AdvanceRecord[],
  key: string | null,
  settings: AppSettingsRead,
): { record: AdvanceRecord; slot: Slot } | null {
  const index = records.findIndex((record) => record.key === key);
  if (index === -1) return null;
  const following = records.slice(index + 1);
  for (const record of following) {
    const slot = firstSlot(record.slots, settings);
    if (slot) return { record, slot };
  }
  return null;
}

/** The row the URL opens, keyed as its record is. */
function routedKey(): string | null {
  const item = routedItem();
  if (item) return item.kind === "item" ? itemKey(item.id) : tmdbKey(routeScope().tab, item.tmdbId);
  const collectionId = routedCollectionId();
  if (collectionId !== null) return collectionKey(collectionId);
  const entry = routedCatalogEntry();
  return entry && catalogKey(entry);
}

/** The walk that reached the open row in the sidebar's current view, if any. */
function ongoingWalk(): AdvanceWalk | null {
  const { walk, view } = sidebarState;
  return walk?.key === routedKey() && walk.view === view ? walk : null;
}

/**
 * The rows the sidebar showed when the walk reached the open row. A selection
 * can change what the list sorts or filters by, such as a poster's shape, and
 * move the row it was made on; the walk keeps the order the user was going
 * through. It starts again from the live list when the user opens another row
 * or changes the sidebar's view.
 */
function currentWalk(): AdvanceWalk {
  sidebarState.walk = ongoingWalk() ?? {
    key: routedKey(),
    view: sidebarState.view,
    records: sidebarState.records,
  };
  return sidebarState.walk;
}

/** Fetch what the row auto-advance would open next shows, so it shows at once when it does. */
export function preloadNext(): void {
  const settings = settingsState.current;
  if (settings.auto_advance !== "slots_and_items") return;
  const { records } = ongoingWalk() ?? sidebarState;
  const next = nextRow(records, routedKey(), settings);
  next?.record.preload?.(next.slot);
}

/** Capture before the request, so a late response cannot replace a newer selection. */
export function beginAutoAdvance(): AdvanceContext {
  latest = { walk: currentWalk(), navigations: navigationCount() };
  return latest;
}

/** Whether nothing was selected since, and the user stays where the selection was made. */
function isCurrent(context: AdvanceContext): boolean {
  return context === latest && context.navigations === navigationCount();
}

/**
 * After *slot* was saved, move on as the settings say: to the next slot of the
 * open row, which *page* tells with everything its page knows, else the next row.
 */
export async function advance(
  context: AdvanceContext,
  slot: Slot,
  page: () => AdvanceRecord | null | Promise<AdvanceRecord | null>,
): Promise<void> {
  // A snapshot: loading settings replaces the object rather than changing it.
  const settings = settingsState.current;
  if (settings.auto_advance === "off" || !inWorkflow(slot, settings)) return;
  const record = await page();
  if (!record || !isCurrent(context)) return;
  const index = record.slots.findIndex((each) => each.slot === slot);
  if (index === -1) return;
  const following = firstSlot(record.slots.slice(index + 1), settings);
  setTimeout(() => {
    if (!isCurrent(context)) return;
    if (following) {
      record.open(following);
      return;
    }
    if (settings.auto_advance !== "slots_and_items") return;
    const next = nextRow(context.walk.records, record.key, settings);
    if (!next) return;
    context.walk.key = next.record.key;
    next.record.open(next.slot);
  }, AUTO_ADVANCE_DELAY_MS);
}

/**
 * Show the item a TMDB title's first selection stored, in the library and in
 * the title's place on the page, then advance as after any other selection.
 *
 * The item replaces the title's history entry, so Back never returns to the
 * TMDB page of a title Overture has stored. Nothing moves when the user has
 * left the title meanwhile.
 */
export async function openStored(
  context: AdvanceContext,
  item: MediaItemRead,
  slot: Slot,
): Promise<void> {
  upsertLibraryItem(item);
  if (!isCurrent(context)) return;
  const { walk } = context;
  const stored = itemRecord(item);
  walk.records = walk.records.map((record) => (record.key === walk.key ? stored : record));
  walk.key = stored.key;
  replaceWithItem(item, slot);
  context.navigations = navigationCount();
  await advance(context, slot, async () => itemPageRecord(item));
}
