import { fireEvent, screen, waitFor, within } from "@testing-library/svelte";
import { tick } from "svelte";
import { beforeEach, describe, expect, it, onTestFinished, vi } from "vitest";
import DetailPanel from "../../../../lib/components/detail/DetailPanel.svelte";
import { queryClient } from "../../../../lib/rest/queryClient";
import { navigate, route } from "../../../../lib/router/routes";
import { downloadState } from "../../../../lib/stores/downloadState.svelte";
import { settingsState } from "../../../../lib/stores/settingsState.svelte";
import {
  getCatalogStatusOptions,
  getServerWebLinksQueryKey,
} from "../../../../generated/rest/@tanstack/svelte-query.gen";
import {
  appSettings,
  assetFile,
  itemDownload,
  catalogStatus,
  itemSubject,
  mediaItem,
  mediaServers,
  mediaSummary,
  season,
  withAsset,
  tmdbPreview,
} from "../../../helpers/fixtures";
import type { AssetRemovalRequest } from "../../../../generated/rest/types.gen";
import { mockFetchRoutes, type FetchCall } from "../../../helpers/fetch";
import { settleConfirmation } from "../../../helpers/notifications";
import { renderWithQueryClient } from "../../../helpers/render";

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
const preview = tmdbPreview({
  media_type: "movie" as const,
  tmdb_id: 603,
  title: "The Matrix",
  year: 1999,
  imdb_id: "tt0133093",
  poster_url: "https://image.tmdb.org/t/p/original/matrix.jpg",
  poster_preview_url: "https://image.tmdb.org/t/p/w342/matrix.jpg",
});

// The title is the heading beside it, so the poster image has no name of its own.
const posterImage = (container: HTMLElement) =>
  container.querySelector<HTMLImageElement>(":scope .detail-poster img");

describe("DetailPanel", () => {
  beforeEach(() => {
    queryClient.clear();
  });

  it("shows a TMDB title without the controls of a stored record", () => {
    const { container } = renderWithQueryClient(DetailPanel, {
      subject: { kind: "tmdb", preview },
      view: "poster",
    });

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
    expect(screen.getByRole("tab", { name: "Art" }).querySelector("[data-tone]")).toHaveAttribute(
      "data-tone",
      "danger",
    );
    expect(screen.queryByRole("button", { name: /^Clear/ })).not.toBeInTheDocument();
  });

  it("draws each section's status in the sidebar's tones, each icon clearing what it holds", () => {
    renderWithQueryClient(DetailPanel, {
      subject: itemSubject(
        mediaItem({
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
      ),
      view: "poster",
    });
    const tone = (el: HTMLElement) => el.querySelector<HTMLElement>(".status-icon")?.dataset.tone;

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
      subject: itemSubject(
        mediaItem({
          id: 7,
          copies: [
            { server_id: 1, server_item_id: "p1", library_id: "1:movies" },
            { server_id: 1, server_item_id: "p2", library_id: "1:4k" },
            { server_id: 2, server_item_id: "j1", library_id: "2:movies" },
          ],
        }),
      ),
      view: "poster",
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
      subject: itemSubject(
        mediaItem({
          id: 7,
          copies: [{ server_id: 9, server_item_id: "p1", library_id: "9:movies" }],
        }),
      ),
      view: "poster",
    });
    expect(screen.getByTitle("Open in the media server")).toHaveAttribute(
      "href",
      "https://gone.test/p1",
    );
  });

  it("offers the record controls once the item is stored", () => {
    renderWithQueryClient(DetailPanel, {
      subject: itemSubject(mediaItem({ id: 7, title: "The Matrix" })),
      view: "poster",
    });

    expect(screen.getByTitle("Open database record")).toBeInTheDocument();
    expect(screen.getByTitle("Delete item from database")).toBeInTheDocument();
    const controls = screen.getByRole("group", { name: "Record actions" });
    expect(within(controls).getAllByRole("button")).toHaveLength(3);
  });

  it("opens an item's OvertureDB entry in the same view", async () => {
    queryClient.setQueryData(getCatalogStatusOptions().queryKey, catalogStatus());
    renderWithQueryClient(DetailPanel, {
      subject: itemSubject(mediaItem({ id: 7, title: "Alien", catalog_entry_key: "tmdb-348" })),
      view: "poster",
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
      subject: itemSubject(mediaItem({ id: 7, title: "Alien", catalog_entry_key: "tmdb-348" })),
      view: "poster",
    });
    expect(screen.queryByRole("button", { name: "Open in OvertureDB" })).toBeNull();
  });

  it("keeps the art categories, unselected, and drops paste actions when showing themes", () => {
    renderWithQueryClient(DetailPanel, {
      subject: itemSubject(mediaItem({ id: 7, title: "The Matrix" })),
      view: "theme",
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
    settingsState.load(appSettings());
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
            delivered: false,
            present: false,
          },
        ],
      },
    );
    renderWithQueryClient(DetailPanel, { subject: itemSubject(item), view: "poster" });
    expect(
      screen.getByRole("tab", { name: "Poster" }).closest("[role=presentation]"),
    ).toHaveAttribute("title", "Not yet on Plex");
    await fireEvent.click(screen.getByRole("button", { name: "Open its collection" }));
    await expect.poll(() => route.pathname).toBe("/collections/12-collection");
  });

  it("opens the tabs of a TMDB title", async () => {
    renderWithQueryClient(DetailPanel, {
      subject: { kind: "tmdb", preview },
      view: "theme",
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
    const { container, rerender } = renderWithQueryClient(DetailPanel, {
      subject: itemSubject(chosen),
      view: "poster",
    });
    const poster = () => posterImage(container);
    expect(poster()).toHaveAttribute("src", chosen.assets.poster.url);

    await rerender({
      subject: itemSubject(
        withAsset(chosen, "poster", { url: "https://image.tmdb.org/t/p/original/b.jpg" }),
      ),
    });
    await waitFor(() =>
      expect(poster()).toHaveAttribute("src", "https://image.tmdb.org/t/p/original/b.jpg"),
    );

    await fireEvent.error(poster()!);
    await waitFor(() => expect(poster()).toBeNull());

    await rerender({
      subject: itemSubject(
        withAsset(chosen, "poster", { url: "https://image.tmdb.org/t/p/original/c.jpg" }),
      ),
    });
    await waitFor(() =>
      expect(poster()).toHaveAttribute("src", "https://image.tmdb.org/t/p/original/c.jpg"),
    );

    await rerender({ subject: itemSubject(withAsset(chosen, "poster", { url: null })) });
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
      subject: itemSubject(
        mediaItem({
          id: 7,
          title: "Local",
          folder_path: "/movies/Local",
          assets: { poster: { file: assetFile("p1") }, background: { file: assetFile("b1") } },
        }),
      ),
      view: "poster",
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
    downloadState.replaceSnapshot([]);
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
      subject: itemSubject(local(7, "First", "a")),
      view: "poster",
    });
    const firstPoster = posterImage(container);
    const firstBackground = container.querySelector(":scope .detail-background img");

    await rerender({ subject: itemSubject(local(8, "Second", "b")) });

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
    const { container, rerender } = renderWithQueryClient(DetailPanel, {
      subject: itemSubject(item),
      view: "poster",
    });
    const poster = posterImage(container);

    downloadState.trackQueued(
      "job-1",
      { asset: "poster", media_item_id: item.id },
      "https://images.test/preview.jpg",
    );
    await tick();
    expect(poster).toHaveAttribute("src", "https://images.test/preview.jpg");

    // The same element keeps the preview on screen until the file has loaded.
    const downloaded = withAsset(item, "poster", { file: assetFile("new") });
    await rerender({ subject: itemSubject(downloaded) });
    downloadState.apply(itemDownload("job-1", item.id, "completed"));
    await tick();
    expect(posterImage(container)).toBe(poster);
    expect(poster).toHaveAttribute(
      "src",
      "/api/library/items/7/local-image/poster?t=new&size=display",
    );
  });
});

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
    await navigate("/movies", { replace: true });
  });

  const removable = { count: 1, unavailable: null };
  const removalOptions = {
    forget: removable,
    delete_file: removable,
    delete_from_server: removable,
  };

  /** What each removal sent named, oldest first. */
  const removedTargets = (calls: readonly FetchCall[]) =>
    calls
      .filter((call) => call.url.endsWith("/assets/removal"))
      .map((call) => (JSON.parse(String(call.init.body)) as AssetRemovalRequest).target);

  it("forgets only the season being viewed", async () => {
    const { calls } = mockFetchRoutes({
      "/api/library/items/7/seasons": [
        season({ id: 1, season_num: 1, poster: { url: "https://x/1.jpg", source: "tmdb" } }),
        season({ id: 2, season_num: 2, poster: { url: "https://x/2.jpg", source: "tmdb" } }),
      ],
      "/api/assets/removal-options": removalOptions,
      "/api/assets/removal": { ids: [7], errors: {} },
    });
    renderWithQueryClient(DetailPanel, { subject: itemSubject(firefly), view: "season:2" });

    await fireEvent.click(await screen.findByRole("button", { name: "Clear season poster" }));
    await settleConfirmation(["forget"]);

    await waitFor(() =>
      expect(removedTargets(calls)).toEqual([
        { asset: "season_poster", item_ids: [7], season_id: 2 },
      ]),
    );
  });

  it("clears its art or theme, monitors it and deletes it from its header", async () => {
    const { calls } = mockFetchRoutes({
      "/api/assets/removal-options": removalOptions,
      "/api/assets/removal": { ids: [8], errors: {} },
      "/api/library/items": { item_ids: [8], monitored: false },
      "/api/library/items/removal": { item_ids: [8] },
    });
    renderWithQueryClient(DetailPanel, { subject: itemSubject(alien), view: "poster" });

    await fireEvent.click(screen.getByRole("button", { name: "Clear poster" }));
    await settleConfirmation(["forget"]);
    await waitFor(() => expect(removedTargets(calls).at(-1)?.asset).toBe("poster"));
    await fireEvent.click(screen.getByRole("button", { name: "Clear all art" }));
    await settleConfirmation(["forget"]);
    await waitFor(() => expect(removedTargets(calls).at(-1)?.asset).toBe("art"));
    await fireEvent.click(screen.getByTitle("Monitored - click to unmonitor"));
    await waitFor(() => expect(calls.at(-1)?.init.method).toBe("PATCH"));
    await fireEvent.click(screen.getByRole("tab", { name: "Themes" }));
    await fireEvent.click(await screen.findByRole("button", { name: "Clear theme" }));
    await settleConfirmation(["forget"]);
    await waitFor(() => expect(removedTargets(calls).at(-1)?.asset).toBe("theme"));
    await fireEvent.click(screen.getByTitle("Delete item from database"));
    await settleConfirmation(["confirm"]);
    await waitFor(() => expect(calls.at(-1)?.url).toMatch(/items\/removal$/));
  });

  it("offers no clearing on a season that has no poster of its own", async () => {
    const { calls } = mockFetchRoutes({
      "/api/library/items/7/seasons": [
        season({ id: 1, season_num: 1, poster: { url: "https://x/1.jpg", source: "tmdb" } }),
        season({ id: 2, season_num: 2 }),
      ],
    });
    renderWithQueryClient(DetailPanel, { subject: itemSubject(firefly), view: "season:2" });

    await waitFor(() =>
      expect(calls.map((call) => call.url)).toContain("/api/library/items/7/seasons"),
    );
    await tick();
    expect(screen.queryByRole("button", { name: "Clear season poster" })).toBeNull();
  });

  it("opens another tab while only the title's summary has loaded", async () => {
    renderWithQueryClient(DetailPanel, {
      subject: { kind: "item", shown: mediaSummary({ id: 8, title: "Alien" }), item: null },
      view: "poster",
    });

    await fireEvent.click(screen.getByRole("tab", { name: "Themes" }));

    await waitFor(() => expect(route.pathname).toBe("/movies/8-alien/themes"));
  });

  it("offers to clear an uploaded poster, which has no link", async () => {
    renderWithQueryClient(DetailPanel, {
      subject: itemSubject(
        withAsset(alien, "poster", {
          url: null,
          upload_hash: "a".repeat(64),
          source: "upload",
        }),
      ),
      view: "poster",
    });

    expect(screen.getByRole("button", { name: "Clear poster" })).toBeEnabled();
  });

  it("offers to remove a local poster nothing selects", async () => {
    renderWithQueryClient(DetailPanel, {
      subject: itemSubject(
        withAsset(alien, "poster", { url: null, source: null, file: assetFile("local") }),
      ),
      view: "poster",
    });
    expect(screen.getByRole("button", { name: "Clear poster" })).toBeEnabled();
  });
});
