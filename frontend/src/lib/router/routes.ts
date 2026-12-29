import { isRecord, isString } from "../utils/guards";
import { createRouter, searchParams } from "sv-router";
import type { CatalogTarget } from "../rest/cache";
import { notify } from "../stores/notificationState.svelte";
import { settingsState } from "../stores/settingsState.svelte";
import type { SidebarMode, SidebarSource, SidebarTab } from "../utils/sidebar/sidebarShared";
import { slotSeason, type Slot } from "../utils/artTypes";
import { buildIdSlug, parseCatalogSlug, parseItemSlug, type ItemSlug } from "../utils/slug";

/**
 * Path-based routing for the whole app.
 *
 * URL shape:
 *   /movies                                    items, nothing selected
 *   /movies/:itemSlug                          an item ("{id}-{title}", or
 *                                              "tmdb-{tmdbId}-{title}" for a TMDB title
 *                                              not yet stored), default detail tab
 *   /movies/:itemSlug/art/:subtab              art tab (poster|background|seasons)
 *   /movies/:itemSlug/art/seasons/:seasonNum   a season's art, by season number
 *   /movies/:itemSlug/themes                   themes tab
 *   /collections                               collections, of movies and shows
 *   /collections/:collectionSlug/...           a collection ("{id}-{title}"), with its
 *                                              configuration, art and themes views
 *   /collections/groups/:groupName             a collection group, by name
 *   /collections/new                           a new collection; `?tmdb_id=` seeds it
 *                                              with a TMDB franchise
 *   /overturedb/movies|shows|collections/...   the OvertureDB catalog, in the same shape
 * `/shows/...` mirrors `/movies/...`.
 *
 * The path names what the detail panel shows. The query holds only what the
 * path does not: the sidebar's own state, such as `?group=` for the group it
 * lists when that is not the group the page shows, and its TMDB search.
 *
 * Library slugs lead with the stored ID, which drives lookups; the title is only
 * there to make links readable. Catalog entries have no stored ID, so their slug
 * is the entry's file name (`tmdb-603`), which identifies it in OvertureDB too.
 * Seasons are addressed by number, which stays meaningful to a person reading
 * the URL.
 *
 * Route components are imported lazily, so the `goTo*` helpers stay cheap to load.
 */

/** What a library collection's page shows, which also has its settings. */
export type CollectionView = "configure" | Slot;

/** A stored item, or a TMDB title that its first selection stores. */
type SelectableItem = { title: string; media_type: SidebarTab } & (
  { id: number } | { id?: never; tmdb_id: number }
);
type SelectableCollection = { id: number; title: string };

const loadLibraryPage = async () => import("./pages/LibraryPage.svelte");
const loadCollectionPage = async () => import("./pages/CollectionPage.svelte");
const loadCollectionGroupPage = async () => import("./pages/CollectionGroupPage.svelte");
const loadItemPage = async () => import("./pages/ItemPage.svelte");
const loadRedirectToLibrary = async () => import("./pages/RedirectToLibrary.svelte");

/** The addresses of a title, collection or catalog entry and its slots, all shown by *page*. */
function slotRoutes<T>(page: T) {
  return {
    "/": page,
    "/art": page,
    "/art/:subtab": page,
    "/art/seasons/:seasonNum": page,
    "/themes": page,
  };
}

const collectionSubroutes = {
  "/new": loadCollectionPage,
  "/": loadCollectionPage,
  "/groups/:groupName": loadCollectionGroupPage,
  "/:collectionSlug": slotRoutes(loadCollectionPage),
};

const mediaTypeRoutes = {
  "/": loadLibraryPage,
  "/:itemSlug": slotRoutes(loadItemPage),
};

const catalogTypeRoutes = {
  "/": loadLibraryPage,
  "/:entrySlug": slotRoutes(async () => import("./pages/CatalogEntryPage.svelte")),
};

let navigations = 0;

const router = createRouter({
  hooks: {
    beforeLoad() {
      navigations++;
    },
    // A page whose code cannot be loaded leaves the one shown in place, so say
    // so rather than leaving a click without an answer.
    onError() {
      notify.error("The page could not be loaded. Check the connection to Overture.", {
        title: "Could not open this page",
        action: { label: "Reload", run: () => location.reload() },
      });
    },
  },
  "/movies": mediaTypeRoutes,
  "/shows": mediaTypeRoutes,
  "/collections": collectionSubroutes,
  "/overturedb": {
    layout: async () => import("./pages/CatalogLayout.svelte"),
    "/movies": catalogTypeRoutes,
    "/shows": catalogTypeRoutes,
    "/collections": catalogTypeRoutes,
  },
  // Anything unmatched (including a bare "/") opens an available library.
  "*": loadRedirectToLibrary,
});

// sv-router returns plain functions, which its types declare as methods; its
// own documentation destructures them.
// eslint-disable-next-line @typescript-eslint/unbound-method -- see above
export const { navigate, route } = router;
// eslint-disable-next-line @typescript-eslint/unbound-method -- see above
const { p } = router;

/**
 * How many navigations have started. One counts at once, while `route` shows
 * the page being left until the next has loaded.
 */
export function navigationCount(): number {
  return navigations;
}

/** The stored item or TMDB title the URL opens. */
export function routedItem(): ItemSlug | null {
  return parseItemSlug(route.params.itemSlug);
}

/** The ID of the stored item the URL opens. */
export function routedItemId(): number | null {
  const slug = routedItem();
  return slug?.kind === "item" ? slug.id : null;
}

/** The ID of the collection the URL opens. */
export function routedCollectionId(): number | null {
  const slug = parseItemSlug(route.params.collectionSlug);
  return slug?.kind === "item" ? slug.id : null;
}

/** The slot the URL names, or null on a bare address. */
function namedSlot(): Slot | null {
  const { pathname, params } = route;
  if (pathname.endsWith("/themes")) return "theme";
  if (!pathname.includes("/art")) return null;
  if (params.seasonNum) return `season:${Number(params.seasonNum)}`;
  return params.subtab === "background" || params.subtab === "seasons" ? params.subtab : "poster";
}

/** The slot a title or catalog entry is open on; a bare address opens the configured tab. */
export function routedSlot(): Slot {
  return namedSlot() ?? settingsState.initial_slot;
}

export function routedCollectionView(): CollectionView {
  return namedSlot() ?? "configure";
}

/** Where *slot* is under its title, collection or catalog entry; null is the bare address. */
function slotPath(slot: Slot | null) {
  if (slot === null) return "";
  if (slot === "theme") return "/themes";
  return slotSeason(slot) === null ? "/art/:subtab" : "/art/seasons/:seasonNum";
}

/** What {@link slotPath} names in its address. */
function slotParams(slot: Slot | null) {
  return { subtab: String(slot), seasonNum: String(slot && slotSeason(slot)) };
}

function collectionRoute(collection: SelectableCollection, view: CollectionView) {
  const slot = view === "configure" ? null : view;
  const collectionSlug = buildIdSlug(collection.id, collection.title);
  return {
    path: `/collections/:collectionSlug${slotPath(slot)}`,
    params: { collectionSlug, ...slotParams(slot) },
  } as const;
}

/** Open a collection, on its settings unless a slot is named; `hash` names a section of them. */
export function goToCollection(
  collection: SelectableCollection,
  view: CollectionView = "configure",
  hash?: string,
): void {
  const { path, params } = collectionRoute(collection, view);
  void navigate(path, { params, search: sidebarSearch(), hash });
}

/** A link to a collection's slot or settings. */
export function collectionHref(collection: SelectableCollection, view: CollectionView): string {
  const { path, params } = collectionRoute(collection, view);
  return p(path, { params });
}

/** The URL owns the sidebar's source, tab and mode together. */
export function routeScope(): { source: SidebarSource; tab: SidebarTab; mode: SidebarMode } {
  const parts = route.pathname.split("/").filter(Boolean);
  if (parts[0] === "collections") return { source: "library", tab: "movie", mode: "collections" };
  if (parts[0] !== "overturedb") {
    return { source: "library", tab: parts[0] === "shows" ? "show" : "movie", mode: "items" };
  }
  return {
    source: "overturedb",
    tab: parts[1] === "shows" ? "show" : "movie",
    mode: parts[1] === "collections" ? "collections" : "items",
  };
}

export function routedCatalogEntry(): CatalogTarget | null {
  const scope = routeScope();
  const entryKey = parseCatalogSlug(route.params.entrySlug);
  return scope.source === "overturedb" && entryKey
    ? { media_type: scope.mode === "collections" ? "collection" : scope.tab, entry_key: entryKey }
    : null;
}

function catalogBase(type: CatalogTarget["media_type"]) {
  return type === "collection"
    ? "/overturedb/collections"
    : type === "show"
      ? "/overturedb/shows"
      : "/overturedb/movies";
}

export function goToCatalog(tab: SidebarTab, mode: SidebarMode = "items"): void {
  void navigate(catalogBase(mode === "collections" ? "collection" : tab));
}

/** Open a catalog identity, whose key remains resolvable when another ID is added. */
export function goToCatalogEntry(entry: CatalogTarget, slot: Slot | null = null): void {
  void navigate(`${catalogBase(entry.media_type)}/:entrySlug${slotPath(slot)}`, {
    params: { entrySlug: entry.entry_key, ...slotParams(slot) },
    search: sidebarSearch(),
  });
}

function tabBase(tab: SidebarTab): "/movies" | "/shows" {
  return tab === "show" ? "/shows" : "/movies";
}

function itemSlug(item: SelectableItem): string {
  return buildIdSlug(item.id ?? `tmdb-${item.tmdb_id}`, item.title);
}

/** Navigate to the root library view (items mode, nothing selected) for a tab. */
export function goToLibrary(tab: SidebarTab): void {
  void navigate(tabBase(tab));
}

/** The query parameter naming the group the sidebar lists, away from that group's page. */
const GROUP_PARAM = "group";

/** Navigate to the collections list, optionally inside a group. */
export function goToCollectionsList(group?: string): void {
  void navigate("/collections", { search: group ? { [GROUP_PARAM]: group } : {} });
}

/** Close the open collection, leaving the sidebar where it is, such as in a group. */
export function closeCollection(): void {
  void navigate("/collections", { search: sidebarSearch() });
}

/** Open a new collection's form, empty or seeded with a TMDB franchise. */
export function goToNewCollection(tmdbId?: number): void {
  void navigate("/collections/new", {
    search: tmdbId === undefined ? {} : { tmdb_id: tmdbId },
    // The form it opens, kept in its history entry.
    state: { form: crypto.randomUUID() },
  });
}

/** Which new collection's form the URL opens: each navigation to one opens a fresh form. */
export function routedNewCollectionForm(): string {
  return isRecord(route.state) && isString(route.state.form) ? route.state.form : "";
}

/** The group the URL opens, by name. */
export function routedGroup(): string | null {
  return route.pathname.startsWith("/collections/groups/")
    ? (route.params.groupName ?? null)
    : null;
}

/**
 * Open a group's page, whose sidebar lists the group; `hash` names a section to
 * show. Unmanaged gathers what Overture does not manage, so it has no page.
 */
export function goToGroup(group: string, hash?: string): void {
  void navigate("/collections/groups/:groupName", { params: { groupName: group }, hash });
}

/** A link to a group's page. */
export function groupHref(group: string): string {
  return p("/collections/groups/:groupName", { params: { groupName: group } });
}

/**
 * The text of the URL's *key* query parameter, as written.
 *
 * `searchParams.get` reads "2024" as a number and "true" as a boolean, which a
 * group name or a search may be.
 */
export function searchText(key: string): string | null {
  return searchParams.toURLSearchParams().get(key);
}

/** The group the sidebar lists the collections of: the one opened there, or the open group's. */
export function sidebarGroup(): string | null {
  return searchText(GROUP_PARAM) ?? routedGroup();
}

export function openSidebarGroup(group: string | null): void {
  if (group === null) searchParams.delete(GROUP_PARAM);
  else searchParams.set(GROUP_PARAM, group);
}

/** The sidebar's state, which a page it opens keeps in its query. */
function sidebarSearch(): Record<string, string> {
  const search: Record<string, string> = {};
  const group = sidebarGroup();
  if (group !== null) search[GROUP_PARAM] = group;
  for (const key of ["tmdb_collection", "tmdb_query"]) {
    const value = searchText(key);
    if (value !== null) search[key] = value;
  }
  return search;
}

/** The address of *item*, on *slot* when one is named. */
function itemRoute(item: SelectableItem, slot: Slot | null) {
  return {
    path: `${tabBase(item.media_type)}/:itemSlug${slotPath(slot)}`,
    params: { itemSlug: itemSlug(item), ...slotParams(slot) },
  } as const;
}

/**
 * Open *item*, on *slot* when one is named; resolves once its route, loaded
 * lazily, is shown.
 */
export async function goToItem(item: SelectableItem, slot: Slot | null = null): Promise<unknown> {
  const { path, params } = itemRoute(item, slot);
  return navigate(path, { params, search: sidebarSearch() });
}

/** Show *item* on *slot* in place of the current history entry. */
export function replaceWithItem(item: SelectableItem, slot: Slot): void {
  const { path, params } = itemRoute(item, slot);
  void navigate(path, { params, replace: true, search: sidebarSearch() });
}

/** A link to *item* on *slot*. */
export function itemHref(item: SelectableItem, slot: Slot): string {
  const { path, params } = itemRoute(item, slot);
  return p(path, { params });
}

export { searchParams } from "sv-router";
