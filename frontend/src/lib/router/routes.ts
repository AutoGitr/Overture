import { isRecord, isString } from "../utils/guards";
import { createRouter, searchParams } from "sv-router";
import type { ArtType } from "../../generated/rest/types.gen";
import type { CatalogTarget } from "../rest/cache";
import { notify } from "../stores/notificationState.svelte";
import { settingsState } from "../stores/settingsState.svelte";
import type { SidebarMode, SidebarSource, SidebarTab } from "../utils/sidebar/sidebarShared";
import type { AssetMode } from "../utils/artTypes";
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

export type ArtSubTab = "poster" | "background" | "seasons";

/** A stored item, or a TMDB title that its first selection stores. */
type SelectableItem = { title: string; media_type: SidebarTab } & (
  { id: number } | { id?: never; tmdb_id: number }
);
type SelectableCollection = { id: number; title: string };
type SelectableSeason = { season_num: number };

const loadLibraryPage = async () => import("./pages/LibraryPage.svelte");
const loadCollectionPage = async () => import("./pages/CollectionPage.svelte");
const loadCollectionGroupPage = async () => import("./pages/CollectionGroupPage.svelte");
const loadItemPage = async () => import("./pages/ItemPage.svelte");
const loadRedirectToLibrary = async () => import("./pages/RedirectToLibrary.svelte");

const itemSubroutes = {
  "/": loadItemPage,
  "/art": loadItemPage,
  "/art/:subtab": loadItemPage,
  "/art/seasons/:seasonNum": loadItemPage,
  "/themes": loadItemPage,
};

const collectionSubroutes = {
  "/new": loadCollectionPage,
  "/": loadCollectionPage,
  "/groups/:groupName": loadCollectionGroupPage,
  "/:collectionSlug": {
    "/": loadCollectionPage,
    "/art": loadCollectionPage,
    "/art/:subtab": loadCollectionPage,
    "/themes": loadCollectionPage,
  },
};

const mediaTypeRoutes = {
  "/": loadLibraryPage,
  "/:itemSlug": itemSubroutes,
};

const loadCatalogPage = async () => import("./pages/CatalogPage.svelte");
const loadCatalogEntryPage = async () => import("./pages/CatalogEntryPage.svelte");

// A catalog collection has no seasons; library collections also have a rule and
// settings, which OvertureDB has no part in.
const catalogCollectionSubroutes = {
  "/": loadCatalogEntryPage,
  "/art": loadCatalogEntryPage,
  "/art/:subtab": loadCatalogEntryPage,
  "/themes": loadCatalogEntryPage,
};
const catalogEntrySubroutes = {
  ...catalogCollectionSubroutes,
  "/art/seasons/:seasonNum": loadCatalogEntryPage,
};

function catalogTypeRoutes<T>(entryRoutes: T) {
  return { "/": loadCatalogPage, "/:entrySlug": entryRoutes };
}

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
    "/movies": catalogTypeRoutes(catalogEntrySubroutes),
    "/shows": catalogTypeRoutes(catalogEntrySubroutes),
    "/collections": catalogTypeRoutes(catalogCollectionSubroutes),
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

/** Whether a navigation replaces the current history entry. */
type NavigateOptions = { replace?: boolean };

/** The detail view an item route shows. */
export type ItemView = {
  mode: AssetMode;
  artSubTab: ArtSubTab;
  drillSeasonNum: number | null;
};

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

export type CollectionView = "configure" | AssetMode;

export function routedCollectionView(): CollectionView {
  if (route.pathname.includes("/art")) return "art";
  if (route.pathname.endsWith("/themes")) return "themes";
  return "configure";
}

export function routedCollectionArtType(): "poster" | "background" {
  return route.params.subtab === "background" ? "background" : "poster";
}

const COLLECTION_VIEW_PATHS = {
  configure: "/collections/:collectionSlug",
  art: "/collections/:collectionSlug/art/:subtab",
  themes: "/collections/:collectionSlug/themes",
} as const;

function collectionParams(collection: SelectableCollection, subtab: "poster" | "background") {
  return { collectionSlug: buildIdSlug(collection.id, collection.title), subtab };
}

/** Open a collection's view; `hash` names a configure section to show. */
export function goToCollectionView(
  collection: SelectableCollection,
  view: CollectionView,
  subtab: "poster" | "background" = "poster",
  hash?: string,
): void {
  void navigate(COLLECTION_VIEW_PATHS[view], {
    params: collectionParams(collection, subtab),
    search: sidebarSearch(),
    hash,
  });
}

/** A link to a collection's view. */
export function collectionViewHref(
  collection: SelectableCollection,
  view: CollectionView,
  subtab: "poster" | "background" = "poster",
): string {
  return p(COLLECTION_VIEW_PATHS[view], { params: collectionParams(collection, subtab) });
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
export function goToCatalogEntry(entry: CatalogTarget, view?: ItemView): void {
  const base = catalogBase(entry.media_type);
  const options = {
    params: {
      entrySlug: entry.entry_key,
      subtab: view?.artSubTab ?? "poster",
      seasonNum: String(view?.drillSeasonNum ?? 0),
    },
    search: sidebarSearch(),
  };
  if (!view) void navigate(`${base}/:entrySlug`, options);
  else if (view.mode === "themes") void navigate(`${base}/:entrySlug/themes`, options);
  else if (view.drillSeasonNum !== null && entry.media_type === "show") {
    void navigate("/overturedb/shows/:entrySlug/art/seasons/:seasonNum", options);
  } else void navigate(`${base}/:entrySlug/art/:subtab`, options);
}

/** The detail view the URL names; a bare item route opens the configured tab. */
export function routedItemView(): ItemView {
  const { pathname } = route;
  if (pathname.endsWith("/themes")) {
    return { mode: "themes", artSubTab: "poster", drillSeasonNum: null };
  }
  if (!pathname.includes("/art")) {
    return { mode: settingsState.initial_tab, artSubTab: "poster", drillSeasonNum: null };
  }
  const { seasonNum, subtab } = route.params;
  if (seasonNum) return { mode: "art", artSubTab: "seasons", drillSeasonNum: Number(seasonNum) };
  return {
    mode: "art",
    artSubTab: subtab === "background" || subtab === "seasons" ? subtab : "poster",
    drillSeasonNum: null,
  };
}

/** The artwork slot type an art view shows. */
export function viewArtType(view: ItemView): ArtType {
  return view.artSubTab === "seasons" ? "season_poster" : view.artSubTab;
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

/** Navigate to a specific collection. */
export function goToCollection(collection: SelectableCollection): void {
  void navigate("/collections/:collectionSlug", {
    params: { collectionSlug: buildIdSlug(collection.id, collection.title) },
    search: sidebarSearch(),
  });
}

/** Open *item*'s detail view; resolves once its route, loaded lazily, is shown. */
export async function goToItem(
  item: SelectableItem,
  { replace }: NavigateOptions = {},
): Promise<unknown> {
  return navigate(`${tabBase(item.media_type)}/:itemSlug`, {
    params: { itemSlug: itemSlug(item) },
    replace,
    search: sidebarSearch(),
  });
}

/** The route and parameters of *item* in *view*. */
function itemViewRoute(item: SelectableItem, view: ItemView) {
  const base = `${tabBase(item.media_type)}/:itemSlug` as const;
  const params = {
    itemSlug: itemSlug(item),
    subtab: view.artSubTab,
    seasonNum: String(view.drillSeasonNum),
  };
  if (view.mode === "themes") return { path: `${base}/themes`, params } as const;
  if (view.drillSeasonNum === null) return { path: `${base}/art/:subtab`, params } as const;
  return { path: `${base}/art/seasons/:seasonNum`, params } as const;
}

/** Show *item* in *view*, as when a TMDB title opens as the item it became. */
export function goToItemView(
  item: SelectableItem,
  view: ItemView,
  { replace }: NavigateOptions = {},
): void {
  const { path, params } = itemViewRoute(item, view);
  void navigate(path, { params, replace, search: sidebarSearch() });
}

/** A link to *item* in *view*. */
export function itemViewHref(item: SelectableItem, view: ItemView): string {
  const { path, params } = itemViewRoute(item, view);
  return p(path, { params });
}

/** Navigate to an item's Art tab, on its poster unless another sub-tab is named. */
export function goToItemArt(
  item: SelectableItem,
  { subtab = "poster", ...options }: NavigateOptions & { subtab?: ArtSubTab } = {},
): void {
  goToItemView(item, { mode: "art", artSubTab: subtab, drillSeasonNum: null }, options);
}

/** Navigate to an item's Themes tab. */
export function goToItemThemes(item: SelectableItem, options?: NavigateOptions): void {
  goToItemView(item, { mode: "themes", artSubTab: "poster", drillSeasonNum: null }, options);
}

/** The view of one season's art, or with no season of a show's seasons. */
export function seasonView(seasonNum: number | null): ItemView {
  return { mode: "art", artSubTab: "seasons", drillSeasonNum: seasonNum };
}

/** Drill into a specific season's art for a show. */
export function goToSeason(
  item: SelectableItem,
  season: SelectableSeason,
  options?: NavigateOptions,
): void {
  goToItemView(item, seasonView(season.season_num), options);
}

export { searchParams } from "sv-router";
