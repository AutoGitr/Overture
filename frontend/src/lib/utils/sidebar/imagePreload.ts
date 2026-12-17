import { isRecord } from "../guards";
import { SvelteSet } from "svelte/reactivity";

/**
 * Sources that have loaded in this session. They are in the browser's cache,
 * so an image showing one appears at once instead of waiting.
 */
const loadedSources = new SvelteSet<string>();

/** Preloads in flight at once: few enough that an image on screen never queues behind them. */
const MAX_PRELOADS = 3;

/**
 * Who wants images fetched ahead, most likely shown first: the sidebar row the
 * pointer rests on, then the item auto-advance opens next, then the sidebar's
 * rows around its viewport.
 */
type Purpose = "hover" | "next" | "sidebar";

const queues: Record<Purpose, string[]> = { hover: [], next: [], sidebar: [] };
const inFlight = new Set<string>();

export function isImageLoaded(src: string): boolean {
  return loadedSources.has(src);
}

export function markImageLoaded(src: string): void {
  loadedSources.add(src);
}

/** Whether the browser asks to save data, in which case nothing is fetched ahead. */
function savingData(): boolean {
  // The Network Information API, which only some browsers have.
  return (
    "connection" in navigator &&
    isRecord(navigator.connection) &&
    navigator.connection.saveData === true
  );
}

function pump(): void {
  while (inFlight.size < MAX_PRELOADS) {
    const src = queues.hover.shift() ?? queues.next.shift() ?? queues.sidebar.shift();
    if (src === undefined) return;
    if (loadedSources.has(src) || inFlight.has(src)) continue;
    inFlight.add(src);
    const image = new Image();
    image.fetchPriority = "low";
    image.decoding = "async";
    // As every shown image: a remote artwork site never learns the page.
    image.referrerPolicy = "no-referrer";
    image.addEventListener("load", () => {
      loadedSources.add(src);
      settle(src);
    });
    image.addEventListener("error", () => {
      settle(src);
    });
    image.src = src;
  }
}

function settle(src: string): void {
  inFlight.delete(src);
  pump();
}

/**
 * Fetch images the page is about to show, so they appear at once.
 *
 * Each purpose's sources replace its earlier ones that have not started, so a
 * sidebar window scrolled away from, or a next item no longer next, is never
 * fetched.
 */
export function preloadImages(
  sources: readonly (string | null | undefined)[],
  purpose: Purpose,
): void {
  if (savingData()) return;
  queues[purpose] = sources.filter(
    (src): src is string => !!src && !loadedSources.has(src) && !inFlight.has(src),
  );
  pump();
}
