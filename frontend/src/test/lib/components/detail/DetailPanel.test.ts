import { fireEvent, screen, waitFor, within } from "@testing-library/svelte";
import { tick } from "svelte";
import { beforeEach, describe, expect, it, onTestFinished, vi } from "vitest";
import DetailPanel from "../../../../lib/components/detail/DetailPanel.svelte";
import { queryClient } from "../../../../lib/rest/queryClient";
import { ApiError } from "../../../../lib/rest/transport";
import { navigate, route } from "../../../../lib/router/routes";
import { artPreviewState } from "../../../../lib/stores/artPreviewState.svelte";
import { settingsState } from "../../../../lib/stores/settingsState.svelte";
import {
  getCatalogStatusOptions,
  getItemOptions,
  getServerWebLinksQueryKey,
} from "../../../../generated/rest/@tanstack/svelte-query.gen";
import {
  appSettings,
  assetFile,
  catalogStatus,
  mediaItem,
  mediaServers,
  mediaSummary,
  season,
  withAsset,
} from "../../../helpers/fixtures";
import { renderWithQueryClient } from "../../../helpers/render";

const {
  askRemoval,
  clearAllArt,
  clearArt,
  clearTheme,
  confirmAction,
  deleteItem,
  getSeasons,
  invalidateSeasons,
  refreshItem,
  setMonitored,
  upsertLibraryItem,
} = vi.hoisted(() => ({
  askRemoval: vi.fn(),
  clearAllArt: vi.fn(),
  clearArt: vi.fn(),
  clearTheme: vi.fn(),
  confirmAction: vi.fn(),
  deleteItem: vi.fn(),
  getSeasons: vi.fn(),
  invalidateSeasons: vi.fn(),
  refreshItem: vi.fn(),
  setMonitored: vi.fn(),
  upsertLibraryItem: vi.fn(),
}));

vi.mock("../../../../generated/rest/sdk.gen", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../../generated/rest/sdk.gen")>()),
  removeAllArt: clearAllArt,
  removeArt: clearArt,
  removeTheme: clearTheme,
  deleteItem,
  getSeasons,
  setMonitored,
}));
vi.mock("../../../../lib/features/assetRemoval", () => ({ askRemoval }));
vi.mock("../../../../lib/rest/cache", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../../lib/rest/cache")>()),
  invalidateSeasons,
  refreshItem,
  upsertLibraryItem,
}));
// The panels under the tabs have their own tests; these keep to the header and tabs.
vi.mock(
  "../../../../lib/components/artwork/ArtPanel.svelte",
  async () => import("../../../helpers/EmptyPanel.svelte"),
);
vi.mock(
  "../../../../lib/components/detail/SeasonGrid.svelte",
  async () => import("../../../helpers/EmptyPanel.svelte"),
);
vi.mock(
  "../../../../lib/components/themes/ThemePanel.svelte",
  async () => import("../../../helpers/EmptyPanel.svelte"),
);
vi.mock("../../../../lib/stores/notificationState.svelte", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../../lib/stores/notificationState.svelte")>()),
  confirmAction,
}));

const preview = {
  media_type: "movie" as const,
  tmdb_id: 603,
  title: "The Matrix",
  year: 1999,
  tvdb_id: null,
  imdb_id: "tt0133093",
  poster_url: "https://image.tmdb.org/t/p/original/matrix.jpg",
  poster_preview_url: "https://image.tmdb.org/t/p/w342/matrix.jpg",
  background_url: null,
  existing_item_id: null,
  seasons: [],
};

// The title is the heading beside it, so the poster image has no name of its own.
const posterImage = (container: HTMLElement) =>
  container.querySelector<HTMLImageElement>(":scope .detail-poster img");

describe("DetailPanel", () => {
  beforeEach(() => {
    queryClient.clear();
  });

  it("names movies, shows or collections in the empty state for the open sidebar section", async () => {
    await navigate("/movies", { replace: true });
    const { container } = renderWithQueryClient(DetailPanel);
    expect(container.querySelector(".detail-empty")).toHaveTextContent(
      "Select a movie from the sidebar",
    );

    await navigate("/shows", { replace: true });
    expect(container.querySelector(".detail-empty")).toHaveTextContent(
      "Select a show from the sidebar",
    );

    await navigate("/overturedb/collections", { replace: true });
    expect(container.querySelector(".detail-empty")).toHaveTextContent(
      "Select a collection from the sidebar",
    );
  });

  it("shows a TMDB title without the controls of a stored record", () => {
    const { container } = renderWithQueryClient(DetailPanel, { preview });

    expect(screen.getByRole("heading", { name: "The Matrix" })).toBeInTheDocument();
    // The search result's own poster, already loaded by the sidebar.
    expect(posterImage(container)).toHaveAttribute("src", preview.poster_preview_url);
    // No alt text for a browser to draw in the poster while the image loads.
    expect(posterImage(container)).toHaveAttribute("alt", "");
    expect(screen.getByTitle("IMDb")).toHaveAttribute(
      "href",
      "https://www.imdb.com/title/tt0133093/",
    );
    expect(screen.queryByTitle("Open database record")).not.toBeInTheDocument();
    expect(screen.queryByTitle("Delete item from database")).not.toBeInTheDocument();
    // An unsaved title has missing selections, while TMDB artwork remains a preview.
    expect(screen.getByRole("tab", { name: "Art" }).querySelector("[data-status]")).toHaveAttribute(
      "data-status",
      "danger",
    );
    expect(screen.queryByRole("button", { name: /^Clear/ })).not.toBeInTheDocument();
  });

  it("draws each section's status in the sidebar's tones, each icon clearing what it holds", () => {
    renderWithQueryClient(DetailPanel, {
      item: mediaItem({
        id: 7,
        title: "The Matrix",
        art_status: "partial",
        assets: {
          poster: {
            status: "complete",
            url: "https://image.tmdb.org/t/p/original/a.jpg",
            source: "tmdb",
          },
          background: { status: "missing" },
          theme: { status: "missing" },
        },
      }),
    });
    const tone = (el: HTMLElement) => el.querySelector<HTMLElement>(".status-icon")?.dataset.status;

    expect(tone(screen.getByRole("tab", { name: "Art" }))).toBe("warning");
    expect(screen.getByRole("button", { name: "Clear all art" })).toBeInTheDocument();
    expect(tone(screen.getByRole("tab", { name: "Poster" }))).toBe("success");
    expect(screen.getByRole("button", { name: "Clear poster" })).toBeInTheDocument();
    // Nothing to clear: no clear button.
    expect(screen.queryByRole("button", { name: "Clear background" })).not.toBeInTheDocument();
    expect(tone(screen.getByRole("tab", { name: "Background" }))).toBe("danger");
    expect(screen.queryByRole("button", { name: "Clear theme" })).not.toBeInTheDocument();
    expect(tone(screen.getByRole("tab", { name: "Themes" }))).toBe("danger");
  });

  it("opens the lead server from the poster and every other server from its own badge", () => {
    settingsState.load(appSettings({ media_servers: mediaServers("plex", "jellyfin") }));
    queryClient.setQueryData(getServerWebLinksQueryKey(), [
      { server_id: 1, item: "https://plex.test/item/{id}", collection: "https://plex.test/c/{id}" },
      { server_id: 2, item: "https://jf.test/item/{id}", collection: "https://jf.test/c/{id}" },
    ]);
    renderWithQueryClient(DetailPanel, {
      item: mediaItem({
        id: 7,
        copies: [
          { server_id: 1, server_item_id: "p1", library_id: "1:movies" },
          { server_id: 1, server_item_id: "p2", library_id: "1:4k" },
          { server_id: 2, server_item_id: "j1", library_id: "2:movies" },
        ],
      }),
    });

    expect(screen.getByTitle("Open in Plex")).toHaveAttribute("href", "https://plex.test/item/p1");
    expect(screen.getByRole("link", { name: "Open in Jellyfin" })).toHaveAttribute(
      "href",
      "https://jf.test/item/j1",
    );
    expect(screen.getAllByTitle(/^Open in /)).toHaveLength(2);
  });

  it("opens a copy on a server the settings no longer name", () => {
    settingsState.load(appSettings({ media_servers: [] }));
    queryClient.setQueryData(getServerWebLinksQueryKey(), [
      { server_id: 9, item: "https://gone.test/{id}", collection: "https://gone.test/c/{id}" },
    ]);
    renderWithQueryClient(DetailPanel, {
      item: mediaItem({
        id: 7,
        copies: [{ server_id: 9, server_item_id: "p1", library_id: "9:movies" }],
      }),
    });
    expect(screen.getByTitle("Open in the media server")).toHaveAttribute(
      "href",
      "https://gone.test/p1",
    );
  });

  it("offers the record controls once the item is stored", () => {
    renderWithQueryClient(DetailPanel, { item: mediaItem({ id: 7, title: "The Matrix" }) });

    expect(screen.getByTitle("Open database record")).toBeInTheDocument();
    expect(screen.getByTitle("Delete item from database")).toBeInTheDocument();
    const controls = screen.getByRole("group", { name: "Record actions" });
    expect(within(controls).getAllByRole("button")).toHaveLength(3);
  });

  it("opens an item's OvertureDB entry in the same view", async () => {
    queryClient.setQueryData(getCatalogStatusOptions().queryKey, catalogStatus());
    renderWithQueryClient(DetailPanel, {
      item: mediaItem({ id: 7, title: "Alien", catalog_entry_key: "tmdb-348" }),
    });

    await fireEvent.click(screen.getByRole("button", { name: "Open in OvertureDB" }));

    await waitFor(() => expect(route.pathname).toBe("/overturedb/movies/tmdb-348/art/poster"));
  });

  it.each([
    ["OvertureDB is off", { enabled: false }, true],
    ["sidebar browsing is off", {}, false],
  ] as const)("offers no OvertureDB link while %s", (_case, status, browse) => {
    queryClient.setQueryData(getCatalogStatusOptions().queryKey, catalogStatus(status));
    settingsState.load({ ...settingsState.current, overturedb_browse: browse });
    onTestFinished(() => settingsState.reset());
    renderWithQueryClient(DetailPanel, {
      item: mediaItem({ id: 7, title: "Alien", catalog_entry_key: "tmdb-348" }),
    });
    expect(screen.queryByRole("button", { name: "Open in OvertureDB" })).toBeNull();
  });

  it("keeps the art categories, unselected, and drops paste actions when showing themes", () => {
    renderWithQueryClient(DetailPanel, {
      item: mediaItem({ id: 7, title: "The Matrix" }),
      view: { mode: "themes", artSubTab: "poster", drillSeasonNum: null },
    });
    expect(screen.getByRole("tab", { name: "Themes", selected: true })).toBeInTheDocument();
    const art = within(screen.getByRole("tablist", { name: "Art categories" }));
    const posterTab = art.getByRole("tab", { name: "Poster", selected: false });
    expect(posterTab).toHaveAttribute("tabindex", "0");
    expect(art.getByRole("tab", { name: "Background", selected: false })).toHaveAttribute(
      "tabindex",
      "-1",
    );
    expect(screen.queryByRole("button", { name: /^Paste URL/ })).toBeNull();
    expect(screen.queryByRole("button", { name: "Search YouTube" })).toBeNull();
    expect(screen.getByRole("group", { name: "Record actions" })).toBeInTheDocument();
  });

  it("links the title's collection, and says where its art is not yet", async () => {
    settingsState.load(appSettings({ media_servers: mediaServers("plex") }));
    const item = withAsset(
      mediaItem({ id: 1, title: "Alien", tmdb_collection_id: 8091, library_collection_id: 12 }),
      "poster",
      {
        status: "partial",
        url: "https://image.test/alien.jpg",
        deliveries: [
          {
            server_id: 1,
            channel: "upload",
            required: true,
            delivered: false,
            present: false,
            checked_at: null,
          },
        ],
      },
    );
    renderWithQueryClient(DetailPanel, { item });
    expect(
      screen.getByRole("tab", { name: "Poster" }).closest("[role=presentation]"),
    ).toHaveAttribute("title", "Not yet on Plex");
    await fireEvent.click(screen.getByRole("button", { name: "Open its collection" }));
    await expect.poll(() => route.pathname).toBe("/collections/12-collection");
  });

  it("opens the tabs of a TMDB title", async () => {
    renderWithQueryClient(DetailPanel, {
      preview,
      view: { mode: "themes", artSubTab: "poster", drillSeasonNum: null },
    });
    await fireEvent.click(screen.getByRole("tab", { name: "Background" }));
    await expect.poll(() => route.pathname).toBe("/movies/tmdb-603-the-matrix/art/background");
    await fireEvent.click(screen.getByRole("tab", { name: "Art" }));
    await expect.poll(() => route.pathname).toBe("/movies/tmdb-603-the-matrix/art/poster");
  });
});

describe("DetailPanel poster", () => {
  beforeEach(() => {
    queryClient.clear();
  });

  it("follows selections and clears, and shows the placeholder for a broken image", async () => {
    const chosen = mediaItem({
      id: 7,
      title: "Chosen",
      folder_path: null,
      assets: { poster: { url: "https://image.tmdb.org/t/p/original/a.jpg" } },
    });
    const { container, rerender } = renderWithQueryClient(DetailPanel, { item: chosen });
    const poster = () => posterImage(container);
    expect(poster()).toHaveAttribute("src", chosen.assets.poster.url);

    await rerender({
      item: withAsset(chosen, "poster", { url: "https://image.tmdb.org/t/p/original/b.jpg" }),
    });
    await waitFor(() =>
      expect(poster()).toHaveAttribute("src", "https://image.tmdb.org/t/p/original/b.jpg"),
    );

    await fireEvent.error(poster()!);
    await waitFor(() => expect(poster()).toBeNull());

    await rerender({
      item: withAsset(chosen, "poster", { url: "https://image.tmdb.org/t/p/original/c.jpg" }),
    });
    await waitFor(() =>
      expect(poster()).toHaveAttribute("src", "https://image.tmdb.org/t/p/original/c.jpg"),
    );

    await rerender({ item: withAsset(chosen, "poster", { url: null }) });
    await waitFor(() => expect(poster()).toBeNull());
  });
});

describe("DetailPanel images", () => {
  beforeEach(() => {
    queryClient.clear();
  });

  it("shows the poster by the sidebar's URL and loads it before the background", () => {
    settingsState.show_background_image = true;
    const { container } = renderWithQueryClient(DetailPanel, {
      item: mediaItem({
        id: 7,
        title: "Local",
        folder_path: "/movies/Local",
        assets: { poster: { file: assetFile("p1") }, background: { file: assetFile("b1") } },
      }),
    });

    // The cached display thumbnail the sidebar row loaded, so it is already in the browser cache.
    const poster = posterImage(container);
    expect(poster).toHaveAttribute(
      "src",
      "/api/library/items/7/local-image/poster?t=p1&size=display",
    );
    expect(poster).toHaveAttribute("fetchpriority", "high");
    const background = container.querySelector(":scope .detail-background img");
    expect(background).toHaveAttribute(
      "src",
      "/api/library/items/7/local-image/background?t=b1&size=display",
    );
    expect(background).toHaveAttribute("fetchpriority", "low");
  });
});

describe("DetailPanel image changes", () => {
  beforeEach(() => {
    queryClient.clear();
    artPreviewState.reset();
    settingsState.show_background_image = true;
  });

  const local = (id: number, title: string, hash: string) =>
    mediaItem({
      id,
      title,
      folder_path: `/movies/${title}`,
      assets: { poster: { file: assetFile(hash) }, background: { file: assetFile(hash) } },
    });

  it("never shows the previous item's art while the next item's loads", async () => {
    const { container, rerender } = renderWithQueryClient(DetailPanel, {
      item: local(7, "First", "a"),
    });
    const firstPoster = posterImage(container);
    const firstBackground = container.querySelector(":scope .detail-background img");

    await rerender({ item: local(8, "Second", "b") });

    // New elements: a reused image keeps its old picture until the new one loads.
    expect(firstPoster).not.toBeInTheDocument();
    expect(firstBackground).not.toBeInTheDocument();
    expect(posterImage(container)).toHaveAttribute(
      "src",
      "/api/library/items/8/local-image/poster?t=b&size=display",
    );
  });

  it("shows a chosen poster at once, then the file in the same image", async () => {
    const item = local(7, "Chosen", "old");
    const { container, rerender } = renderWithQueryClient(DetailPanel, { item });
    const poster = posterImage(container);

    artPreviewState.show(item, "poster", "https://images.test/preview.jpg", "job-1");
    await tick();
    expect(poster).toHaveAttribute("src", "https://images.test/preview.jpg");

    // The same element keeps the preview on screen until the file has loaded.
    const downloaded = withAsset(item, "poster", { file: assetFile("new") });
    artPreviewState.itemUpdated(downloaded);
    await rerender({ item: downloaded });
    expect(posterImage(container)).toBe(poster);
    expect(poster).toHaveAttribute(
      "src",
      "/api/library/items/7/local-image/poster?t=new&size=display",
    );
  });
});

const FORGET = { forget: true, delete_file: false, delete_from_server: false };

describe("DetailPanel record actions", () => {
  const firefly = mediaItem({ id: 7, media_type: "show", title: "Firefly" });
  const alien = mediaItem({
    id: 8,
    title: "Alien",
    assets: {
      poster: { url: "https://images.test/poster.jpg", source: "tmdb" },
      theme: { youtube_id: "abc123" },
    },
  });

  beforeEach(async () => {
    queryClient.clear();
    vi.resetAllMocks();
    confirmAction.mockResolvedValue(true);
    askRemoval.mockResolvedValue(FORGET);
    refreshItem.mockResolvedValue(undefined);
    invalidateSeasons.mockResolvedValue(undefined);
    getSeasons.mockResolvedValue([
      season({ id: 1, season_num: 1, poster: { url: "https://x/1.jpg", source: "tmdb" } }),
      season({ id: 2, season_num: 2, poster: { url: "https://x/2.jpg", source: "tmdb" } }),
    ]);
    await navigate("/movies", { replace: true });
  });

  it("forgets every season poster with one request", async () => {
    clearArt.mockResolvedValue({ status: "cleared" });
    renderWithQueryClient(DetailPanel, {
      item: firefly,
      view: { mode: "art", artSubTab: "seasons", drillSeasonNum: null },
    });

    await fireEvent.click(await screen.findByRole("button", { name: "Clear seasons" }));

    await waitFor(() => expect(clearArt).toHaveBeenCalledTimes(1));
    expect(askRemoval).toHaveBeenCalledWith(
      { asset: "season_poster", item_ids: [7], season_id: null },
      "every season poster",
    );
    expect(clearArt).toHaveBeenCalledWith(
      expect.objectContaining({
        path: { item_id: 7, art_type: "season_poster" },
        query: FORGET,
      }),
    );
  });

  it("forgets only the season being viewed", async () => {
    clearArt.mockResolvedValue({ status: "cleared" });
    renderWithQueryClient(DetailPanel, {
      item: firefly,
      view: { mode: "art", artSubTab: "seasons", drillSeasonNum: 2 },
    });

    await fireEvent.click(await screen.findByRole("button", { name: "Clear season poster" }));

    await waitFor(() => expect(clearArt).toHaveBeenCalledOnce());
    expect(clearArt).toHaveBeenCalledWith(
      expect.objectContaining({
        path: { item_id: 7, art_type: "season_poster" },
        query: { ...FORGET, season_id: 2 },
      }),
    );
  });

  it("offers no clearing on a season that has no poster of its own", async () => {
    getSeasons.mockResolvedValue([
      season({ id: 1, season_num: 1, poster: { url: "https://x/1.jpg", source: "tmdb" } }),
      season({ id: 2, season_num: 2 }),
    ]);
    renderWithQueryClient(DetailPanel, {
      item: firefly,
      view: { mode: "art", artSubTab: "seasons", drillSeasonNum: 2 },
    });

    await waitFor(() => expect(getSeasons).toHaveBeenCalled());
    await tick();
    expect(screen.queryByRole("button", { name: "Clear season poster" })).toBeNull();
  });

  it("opens another tab while only the title's summary has loaded", async () => {
    renderWithQueryClient(DetailPanel, {
      item: null,
      summary: mediaSummary({ id: 8, title: "Alien" }),
    });

    await fireEvent.click(screen.getByRole("tab", { name: "Themes" }));

    await waitFor(() => expect(route.pathname).toBe("/movies/8-alien/themes"));
  });

  it("offers to clear an uploaded poster, which has no link", async () => {
    renderWithQueryClient(DetailPanel, {
      item: withAsset(alien, "poster", {
        url: null,
        upload_hash: "a".repeat(64),
        source: "upload",
      }),
    });

    expect(screen.getByRole("button", { name: "Clear poster" })).toBeEnabled();
  });

  it("offers to remove a local poster nothing selects", async () => {
    renderWithQueryClient(DetailPanel, {
      item: withAsset(alien, "poster", { url: null, source: null, file: assetFile("local") }),
    });
    expect(screen.getByRole("button", { name: "Clear poster" })).toBeEnabled();
  });

  it("removes what was chosen and leaves the update to the live connection", async () => {
    const removal = { forget: false, delete_file: true, delete_from_server: true };
    askRemoval.mockResolvedValue(removal);
    clearArt.mockResolvedValue({ status: "cleared" });
    renderWithQueryClient(DetailPanel, { item: alien });

    await fireEvent.click(screen.getByRole("button", { name: "Clear poster" }));

    await waitFor(() => expect(clearArt).toHaveBeenCalledOnce());
    expect(askRemoval).toHaveBeenCalledWith(
      { asset: "poster", item_ids: [8], season_id: null },
      "the poster",
    );
    expect(clearArt).toHaveBeenCalledWith(
      expect.objectContaining({ path: { item_id: 8, art_type: "poster" }, query: removal }),
    );
    expect(refreshItem).not.toHaveBeenCalled();
    expect(invalidateSeasons).not.toHaveBeenCalled();
  });

  it("forgets every artwork selection with one request", async () => {
    clearAllArt.mockResolvedValue({ status: "cleared" });
    renderWithQueryClient(DetailPanel, { item: alien });

    await fireEvent.click(screen.getByRole("button", { name: "Clear all art" }));

    await waitFor(() =>
      expect(clearAllArt).toHaveBeenCalledWith(
        expect.objectContaining({ path: { item_id: 8 }, query: FORGET }),
      ),
    );
    expect(askRemoval).toHaveBeenCalledWith({ asset: "art", item_ids: [8] }, "all of its art");
  });

  it("changes nothing when a confirmation is declined", async () => {
    confirmAction.mockResolvedValue(false);
    askRemoval.mockResolvedValue(null);
    const { rerender } = renderWithQueryClient(DetailPanel, {
      item: alien,
      view: { mode: "art", artSubTab: "poster", drillSeasonNum: null },
    });

    await fireEvent.click(screen.getByRole("button", { name: "Clear all art" }));
    await rerender({
      item: alien,
      view: { mode: "themes", artSubTab: "poster", drillSeasonNum: null },
    });
    await fireEvent.click(screen.getByRole("tab", { name: "Themes" }));
    await fireEvent.click(screen.getByRole("button", { name: "Clear theme" }));
    await fireEvent.click(screen.getByTitle("Delete item from database"));

    await waitFor(() => expect(confirmAction).toHaveBeenCalledOnce());
    expect(askRemoval).toHaveBeenCalledTimes(2);
    expect(clearAllArt).not.toHaveBeenCalled();
    expect(clearTheme).not.toHaveBeenCalled();
    expect(deleteItem).not.toHaveBeenCalled();
  });

  it("removes the theme as chosen", async () => {
    clearTheme.mockResolvedValue({ status: "cleared" });
    renderWithQueryClient(DetailPanel, {
      item: alien,
      view: { mode: "themes", artSubTab: "poster", drillSeasonNum: null },
    });

    await fireEvent.click(screen.getByRole("tab", { name: "Themes" }));
    await fireEvent.click(screen.getByRole("button", { name: "Clear theme" }));

    await waitFor(() =>
      expect(clearTheme).toHaveBeenCalledWith(
        expect.objectContaining({ path: { item_id: 8 }, query: FORGET }),
      ),
    );
  });

  it("reports a failed action and leaves the item as it was", async () => {
    clearTheme.mockRejectedValue(new ApiError("Theme is being downloaded", 409));
    renderWithQueryClient(DetailPanel, {
      item: alien,
      view: { mode: "themes", artSubTab: "poster", drillSeasonNum: null },
    });

    await fireEvent.click(screen.getByRole("tab", { name: "Themes" }));
    await fireEvent.click(screen.getByRole("button", { name: "Clear theme" }));

    expect(await screen.findByText("Theme is being downloaded")).toBeInTheDocument();
  });

  it("toggles monitoring with the server's answer, keeping what changed meanwhile", async () => {
    const key = getItemOptions({ path: { item_id: alien.id } }).queryKey;
    const newer = { ...alien, title: "Alien (Director's Cut)" };
    setMonitored.mockImplementation(async () => {
      // A live update lands while the request runs.
      queryClient.setQueryData(key, newer);
      return { monitored: false };
    });
    renderWithQueryClient(DetailPanel, { item: alien });

    await fireEvent.click(screen.getByTitle("Monitored - click to unmonitor"));

    await waitFor(() =>
      expect(queryClient.getQueryData(key)).toEqual({ ...newer, monitored: false }),
    );
    expect(setMonitored).toHaveBeenCalledWith(
      expect.objectContaining({ path: { item_id: 8 }, body: { monitored: false } }),
    );
  });

  it("removes a show from Overture and returns to the shows library", async () => {
    deleteItem.mockResolvedValue({ status: "deleted" });
    renderWithQueryClient(DetailPanel, { item: firefly });

    await fireEvent.click(screen.getByTitle("Delete item from database"));

    await waitFor(() => expect(route.pathname).toBe("/shows"));
    expect(confirmAction).toHaveBeenCalledWith(
      expect.objectContaining({ title: "Remove Firefly from Overture?" }),
    );
    expect(deleteItem).toHaveBeenCalledWith(expect.objectContaining({ path: { item_id: 7 } }));
  });
});
