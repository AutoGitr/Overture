import { tick } from "svelte";
import { present } from "../present";

/** How long a revealed section is kept in place while what loads around it settles. */
const SETTLE_MS = 1500;

/** What ends the settling: the person taking over the scrolling. */
const TAKEOVER_EVENTS = ["wheel", "touchstart", "keydown", "pointerdown"] as const;

let settling: AbortController | null = null;

function scrollParent(element: HTMLElement): HTMLElement {
  for (let parent = element.parentElement; parent; parent = parent.parentElement) {
    if (/(auto|scroll)/.test(getComputedStyle(parent).overflowY)) return parent;
  }
  // The page is in standards mode, where the root element scrolls the viewport.
  return document.documentElement;
}

/**
 * Bring a page section into view: put its top at the top of the scrolling area
 * and move focus there, so a section link lands on it wherever it was.
 *
 * The page below a late section may be too short for its top to reach the top,
 * so the section's container gets just enough space after it; and what loads
 * above it can still move it, so it is kept in place until that settles or the
 * person scrolls.
 */
export async function revealSection(id: string): Promise<void> {
  settling?.abort();
  const controller = new AbortController();
  settling = controller;
  const section = document.getElementById(id);
  if (!section) return;
  // A section just opened renders on the next tick; scrolling before would stop short.
  await tick();
  // A section asked for meanwhile is the one to show.
  if (controller.signal.aborted) return;
  // Every section stands inside the page's body.
  const container = present(section.parentElement, "The section's container");
  const scroller = scrollParent(section);
  const margin = Number.parseFloat(getComputedStyle(section).scrollMarginTop) || 0;

  const place = () => {
    container.style.paddingBlockEnd = "";
    const top = scroller === document.documentElement ? 0 : scroller.getBoundingClientRect().top;
    const offset = section.getBoundingClientRect().top - top - margin;
    const room = scroller.scrollHeight - scroller.clientHeight - scroller.scrollTop;
    if (offset > room) container.style.paddingBlockEnd = `${offset - room}px`;
    scroller.scrollTop += offset;
  };

  place();
  section.focus({ preventScroll: true });

  const observer = new ResizeObserver(place);
  // Anything between the section and the scrolling area growing moves it.
  for (let element: HTMLElement | null = section; element && element !== scroller;) {
    observer.observe(element);
    element = element.parentElement;
  }
  const stop = () => controller.abort();
  for (const event of TAKEOVER_EVENTS) {
    window.addEventListener(event, stop, { once: true, passive: true, signal: controller.signal });
  }
  const timer = setTimeout(stop, SETTLE_MS);
  controller.signal.addEventListener("abort", () => {
    observer.disconnect();
    clearTimeout(timer);
  });
}
