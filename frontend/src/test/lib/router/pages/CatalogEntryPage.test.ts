import { fireEvent, screen, waitFor, within } from "@testing-library/svelte";
import { beforeEach, describe, expect, it } from "vitest";
import {
  getCatalogEntryOptions,
  getCatalogStatusOptions,
} from "../../../../generated/rest/@tanstack/svelte-query.gen";
import type { CatalogDraftUpdate } from "../../../../generated/rest/types.gen";
import CatalogEntryPage from "../../../../lib/router/pages/CatalogEntryPage.svelte";
import { queryClient } from "../../../../lib/rest/queryClient";
import { navigate, route } from "../../../../lib/router/routes";
import { settingsState } from "../../../../lib/stores/settingsState.svelte";
import { uiState } from "../../../../lib/stores/uiState.svelte";
import { notificationState } from "../../../../lib/stores/notificationState.svelte";
import { mockFetchRoutes, mockOutage } from "../../../helpers/fetch";
import {
  appSettings,
  artCandidate,
  catalogDetail,
  catalogEntry,
  catalogStatus,
} from "../../../helpers/fixtures";
import { renderWithQueryClient, retryEach } from "../../../helpers/render";

const poster = "https://image.tmdb.org/t/p/original/chosen.jpg";

describe("catalog detail drafts", () => {
  beforeEach(async () => {
    queryClient.clear();
    settingsState.load(appSettings());
    queryClient.setQueryData(getCatalogStatusOptions().queryKey, catalogStatus());
    await navigate("/overturedb/movies/:entrySlug/art/:subtab", {
      params: { entrySlug: "tmdb-348", subtab: "poster" },
    });
  });

  function server(initial = catalogDetail()) {
    let detail = initial;
    const result = mockFetchRoutes({
      "/api/catalog/catalog/movie/tmdb-348": () => Response.json(detail),
      "/api/catalog/catalog/movie/tmdb-348/draft": ({ init }: { init: RequestInit }) => {
        detail = {
          ...detail,
          draft:
            init.method === "DELETE"
              ? null
              : { ...(detail.draft ?? detail.entry), ...JSON.parse(String(init.body)) },
        };
        return Response.json(detail);
      },
      "/api/tmdb/movie/348/art/poster/sources": {
        sources: { tmdb: [artCandidate({ url: poster })] },
      },
      "/api/themes/search": { results: [] },
    });
    return result;
  }

  it("shows the canonical catalog response when opened through an identity alias", async () => {
    settingsState.load(appSettings({ tmdb_configured: true }));
    await navigate("/overturedb/shows/:entrySlug/art/:subtab", {
      params: { entrySlug: "tvdb-81189", subtab: "poster" },
    });
    const detail = catalogDetail({
      entry_key: "tmdb-1396",
      entry: catalogEntry({
        media_type: "show",
        title: "Breaking Bad",
        tmdb_id: 1396,
        tvdb_id: 81_189,
        poster_url: "https://image.tmdb.org/t/p/original/catalog.jpg",
      }),
    });
    const { calls } = mockFetchRoutes({
      "/api/catalog/catalog/show/tvdb-81189": detail,
      "/api/tmdb/show/1396/art/poster/sources": {
        sources: { tmdb: [artCandidate({ url: poster })] },
      },
      "/api/catalog/catalog/show/tmdb-1396/draft": {
        ...detail,
        draft: { ...detail.entry, poster_url: poster },
      },
    });
    renderWithQueryClient(CatalogEntryPage);

    expect(await screen.findByRole("heading", { name: "Breaking Bad" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "TMDb" })).toHaveAttribute(
      "href",
      "https://www.themoviedb.org/tv/1396/images/posters",
    );
    expect(route.pathname).toBe("/overturedb/shows/tvdb-81189/art/poster");
    await fireEvent.click(
      await screen.findByRole("button", { name: "Use artwork 1000x1500 from TMDB" }),
    );
    expect(await screen.findByRole("heading", { name: "OVERTUREDB" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Discard draft" })).toBeInTheDocument();
    expect(
      calls
        .filter(
          (call) =>
            call.url.includes("/catalog/show/") &&
            (!call.init.method || call.init.method === "GET"),
        )
        .map((call) => new URL(call.url, "http://localhost").pathname),
    ).toEqual(["/api/catalog/catalog/show/tvdb-81189"]);
  });

  it("loads collection members for the draft's corrected TMDB identity", async () => {
    settingsState.load(appSettings({ tmdb_configured: true }));
    await navigate("/overturedb/collections/:entrySlug/themes", {
      params: { entrySlug: "tmdb-10" },
    });
    const detail = catalogDetail({
      entry_key: "tmdb-10",
      entry: catalogEntry({ media_type: "collection", title: "Original collection", tmdb_id: 10 }),
      draft: catalogEntry({ media_type: "collection", title: "Corrected collection", tmdb_id: 21 }),
    });
    const { calls } = mockFetchRoutes({
      "/api/catalog/catalog/collection/tmdb-10": detail,
      "/api/tmdb/collections/21": {
        tmdb_id: 21,
        title: "Corrected collection",
        items: [
          {
            kind: "item",
            title: "Corrected member",
            media_type: "movie",
            tmdb_id: 22,
            existing_item_id: null,
            year: 2001,
          },
        ],
      },
      "/api/themes/search": { results: [] },
    });
    renderWithQueryClient(CatalogEntryPage);

    expect(
      await screen.findByRole("button", { name: "Corrected member (2001)" }),
    ).toBeInTheDocument();
    expect(calls.some((call) => call.url.includes("/tmdb/collections/21"))).toBe(true);
    expect(calls.some((call) => call.url.includes("/tmdb/collections/10"))).toBe(false);
  });

  it.each(["movie", "collection"] as const)(
    "shares artwork sources and badges for catalog %s drafts",
    async (mediaType) => {
      settingsState.load(appSettings({ tmdb_configured: true }));
      if (mediaType === "collection") {
        await navigate("/overturedb/collections/:entrySlug/art/:subtab", {
          params: { entrySlug: "tmdb-348", subtab: "poster" },
        });
      }
      const original = "https://image.tmdb.org/t/p/original/catalog.jpg";
      // A collection's poster tab shows the style chosen, Individual by default.
      const field = mediaType === "collection" ? "poster_url_individual" : "poster_url";
      let detail = catalogDetail({
        entry: catalogEntry({ media_type: mediaType, [field]: original }),
      });
      mockFetchRoutes({
        [`/api/catalog/catalog/${mediaType}/tmdb-348`]: () => Response.json(detail),
        [`/api/catalog/catalog/${mediaType}/tmdb-348/draft`]: ({ init }: { init: RequestInit }) => {
          detail = {
            ...detail,
            draft:
              init.method === "DELETE" ? null : catalogEntry({ ...detail.entry, [field]: poster }),
          };
          return Response.json(detail);
        },
        [`/api/tmdb/${mediaType}/348/art/poster/sources`]: {
          sources: {
            tmdb: [artCandidate({ url: poster })],
            overturedb: [artCandidate({ url: original, source: "overturedb" })],
          },
        },
        "/api/tmdb/collections/348": { tmdb_id: 348, title: "Alien", items: [] },
      });
      renderWithQueryClient(CatalogEntryPage);
      await screen.findByRole("heading", { name: "TMDB" });
      expect(screen.queryByRole("heading", { name: "OVERTUREDB" })).toBeNull();
      expect(screen.getByRole("link", { name: "TMDb" })).toContainElement(
        screen.getByAltText("TMDb"),
      );
      expect(screen.getByRole("button", { name: "Clear poster" })).toBeInTheDocument();

      await fireEvent.click(
        screen.getByRole("button", { name: "Use artwork 1000x1500 from TMDB" }),
      );
      expect(await screen.findAllByRole("heading", { name: "OVERTUREDB" })).toHaveLength(1);
      expect(screen.queryByRole("heading", { name: "CATALOG" })).toBeNull();
      expect(screen.queryByRole("heading", { name: "DRAFT" })).toBeNull();
      await fireEvent.click(screen.getByRole("button", { name: "Discard draft" }));
      await waitFor(() => expect(screen.queryByRole("heading", { name: "OVERTUREDB" })).toBeNull());
    },
  );

  it("saves a poster draft and discards it without changing the library", async () => {
    settingsState.load(appSettings({ tmdb_configured: true }));
    const { calls } = server(catalogDetail({ library_item_id: 9 }));
    renderWithQueryClient(CatalogEntryPage);
    await fireEvent.click(
      await screen.findByRole("button", { name: "Use artwork 1000x1500 from TMDB" }),
    );
    expect(await screen.findByText("Draft", { selector: ".badge" })).toBeInTheDocument();
    expect(
      calls
        .filter((call) => call.init.method === "PUT")
        .map((call) => JSON.parse(String(call.init.body))),
    ).toEqual([{ poster_url: poster }]);
    await fireEvent.click(screen.getByRole("button", { name: "Discard draft" }));
    await waitFor(() => expect(screen.queryByRole("button", { name: "Discard draft" })).toBeNull());
    expect(calls.some((call) => call.url.includes("/api/library"))).toBe(false);
    await fireEvent.click(screen.getByRole("button", { name: "Open in library" }));
    await waitFor(() => expect(route.pathname).toBe("/movies/9-alien"));
  });

  it("says no art sources are found when TMDB cannot be asked", async () => {
    server();
    renderWithQueryClient(CatalogEntryPage);

    expect(await screen.findByText("No art sources found.")).toBeInTheDocument();
  });

  it("holds the header's paste while the draft saves", async () => {
    settingsState.load(appSettings({ tmdb_configured: true }));
    mockFetchRoutes({
      "/api/catalog/catalog/movie/tmdb-348": catalogDetail({
        entry: catalogEntry({ poster_url: poster }),
      }),
      "/api/catalog/catalog/movie/tmdb-348/draft": async () => new Promise<Response>(() => {}),
      "/api/tmdb/movie/348/art/poster/sources": {
        sources: { tmdb: [artCandidate({ url: poster })] },
      },
      "/api/themes/search": { results: [] },
    });
    renderWithQueryClient(CatalogEntryPage);
    const paste = await screen.findByRole("button", { name: "Paste URL & save as poster" });
    expect(paste).toBeEnabled();

    // Clearing a tab saves the draft outside the art slot's own saving.
    await fireEvent.click(await screen.findByRole("button", { name: "Clear poster" }));

    await waitFor(() => expect(paste).toBeDisabled());
  });

  it("records a pasted theme and can clear it in the draft", async () => {
    await navigate("/overturedb/movies/:entrySlug/themes", { params: { entrySlug: "tmdb-348" } });
    const { calls } = server(
      catalogDetail({ entry: catalogEntry({ youtube_id_themerrdb: "themerr12345" }) }),
    );
    renderWithQueryClient(CatalogEntryPage);
    const input = await screen.findByLabelText("Search themes");
    await fireEvent.input(input, { target: { value: "https://youtu.be/abcDEF123_4" } });
    await fireEvent.keyDown(input, { key: "Enter" });
    expect(await screen.findByRole("button", { name: "Discard draft" })).toBeInTheDocument();
    expect(calls.find((call) => call.init.method === "PUT")?.init.body).toBe(
      JSON.stringify({ youtube_id_overturedb: "abcDEF123_4" }),
    );
    expect(screen.getByText("ThemerrDB", { selector: ".badge" })).toBeInTheDocument();
    await fireEvent.click(screen.getByRole("button", { name: "Clear theme" }));
    await waitFor(() =>
      expect(calls.findLast((call) => call.init.method === "PUT")?.init.body).toBe(
        JSON.stringify({ youtube_id_overturedb: null }),
      ),
    );
  });

  it("edits backgrounds through the paste fallback and reports refused drafts", async () => {
    await navigate("/overturedb/movies/:entrySlug/art/:subtab", {
      params: { entrySlug: "tmdb-348", subtab: "background" },
    });
    const { calls } = mockFetchRoutes({
      "/api/catalog/catalog/movie/tmdb-348": catalogDetail(),
      "/api/catalog/catalog/movie/tmdb-348/draft": () =>
        Response.json({ detail: "Use catalog artwork" }, { status: 422 }),
    });
    renderWithQueryClient(CatalogEntryPage);
    await screen.findByRole("heading", { name: "Alien" });
    // OvertureDB stores public links only, so it offers no upload.
    expect(screen.queryByRole("button", { name: /^Upload image/ })).toBeNull();
    await fireEvent.click(screen.getByRole("button", { name: "Paste URL & save as background" }));
    await fireEvent.input(await screen.findByLabelText("Image URL"), { target: { value: poster } });
    await fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(
        notificationState.toasts.some((toast) => toast.message === "Use catalog artwork"),
      ).toBe(true),
    );
    expect(calls.find((call) => call.init.method === "PUT")?.init.body).toBe(
      JSON.stringify({ background_url: poster }),
    );
    expect(screen.queryByRole("button", { name: "Discard draft" })).toBeNull();
  });

  it("preserves other season posters when editing or removing season zero", async () => {
    await navigate("/overturedb/shows/:entrySlug/art/seasons/:seasonNum", {
      params: { entrySlug: "tvdb-81189", seasonNum: "0" },
    });
    let detail = catalogDetail({
      entry_key: "tvdb-81189",
      entry: catalogEntry({
        media_type: "show",
        tmdb_id: null,
        tvdb_id: 81_189,
        seasons: [{ season_num: 1, poster_url: poster }],
      }),
    });
    const { calls } = mockFetchRoutes({
      "/api/catalog/catalog/show/tvdb-81189": () => Response.json(detail),
      "/api/catalog/catalog/show/tvdb-81189/draft": ({ init }: { init: RequestInit }) => {
        const body: CatalogDraftUpdate = JSON.parse(String(init.body));
        detail = { ...detail, draft: { ...detail.entry, seasons: body.seasons ?? [] } };
        return Response.json(detail);
      },
    });
    renderWithQueryClient(CatalogEntryPage);
    await screen.findByRole("heading", { name: "Alien" });
    await fireEvent.click(
      screen.getByRole("button", { name: "Paste URL & save as season poster" }),
    );
    await fireEvent.input(await screen.findByLabelText("Image URL"), { target: { value: poster } });
    await fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(detail.draft?.seasons).toEqual([
        { season_num: 0, poster_url: poster },
        { season_num: 1, poster_url: poster },
      ]),
    );
    await fireEvent.click(await screen.findByRole("button", { name: "Clear season poster" }));
    await waitFor(() =>
      expect(detail.draft?.seasons).toEqual([{ season_num: 1, poster_url: poster }]),
    );
    expect(calls.some((call) => call.url.startsWith("/api/tmdb"))).toBe(false);
    await fireEvent.click(screen.getByRole("button", { name: "Alien" }));
    expect(await screen.findByRole("button", { name: "Season 1" })).toBeInTheDocument();
  });

  it("lists collection members with their library links and opens its linked collection", async () => {
    settingsState.load(appSettings({ tmdb_configured: true }));
    await navigate("/overturedb/collections/:entrySlug/themes", {
      params: { entrySlug: "tmdb-10" },
    });
    mockFetchRoutes({
      "/api/catalog/catalog/collection/tmdb-10": catalogDetail({
        entry_key: "tmdb-10",
        entry: catalogEntry({ media_type: "collection", tmdb_id: 10, title: "Star Wars" }),
        library_collection_id: 12,
      }),
      "/api/tmdb/collections/10": {
        tmdb_id: 10,
        title: "Star Wars",
        items: [
          {
            kind: "item",
            title: "A New Hope",
            media_type: "movie",
            tmdb_id: 11,
            existing_item_id: 8,
            year: 1977,
          },
        ],
      },
      "/api/themes/search": { results: [] },
    });
    renderWithQueryClient(CatalogEntryPage);
    const members = await screen.findByRole("region", { name: "Collection members" });
    expect(within(members).getByText("In library")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "TMDb" })).toHaveAttribute(
      "href",
      "https://www.themoviedb.org/collection/10",
    );
    await fireEvent.click(screen.getByRole("button", { name: "Open in library" }));
    await waitFor(() => expect(route.pathname).toBe("/collections/12-star-wars"));
  });

  it("keeps a draft visible if discarding it fails", async () => {
    mockFetchRoutes({
      "/api/catalog/catalog/movie/tmdb-348": catalogDetail({
        draft: catalogEntry({ poster_url: poster }),
      }),
      "/api/catalog/catalog/movie/tmdb-348/draft": () =>
        Response.json({ detail: "Try again" }, { status: 422 }),
    });
    renderWithQueryClient(CatalogEntryPage);
    await fireEvent.click(await screen.findByRole("button", { name: "Discard draft" }));
    await waitFor(() =>
      expect(notificationState.toasts.some((toast) => toast.message === "Try again")).toBe(true),
    );
    expect(screen.getByRole("button", { name: "Discard draft" })).toBeEnabled();
  });

  it("holds discard and clear actions while an artwork draft is saving", async () => {
    settingsState.load(appSettings({ tmdb_configured: true }));
    const initial = catalogDetail({ draft: catalogEntry({ poster_url: poster }) });
    const { promise, resolve: finish } = Promise.withResolvers<Response>();
    mockFetchRoutes({
      "/api/catalog/catalog/movie/tmdb-348": initial,
      "/api/tmdb/movie/348/art/poster/sources": {
        sources: { tmdb: [artCandidate({ url: poster })] },
      },
      "/api/catalog/catalog/movie/tmdb-348/draft": async () => promise,
    });
    renderWithQueryClient(CatalogEntryPage);
    await fireEvent.click(
      await screen.findByRole("button", { name: "Use artwork 1000x1500 from TMDB" }),
    );
    await waitFor(() => {
      expect(screen.getByRole("button", { name: "Discard draft" })).toBeDisabled();
      expect(screen.getByRole("button", { name: "Clear poster" })).toBeDisabled();
    });
    finish(Response.json(initial));
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Discard draft" })).toBeEnabled(),
    );
  });

  it("does not request a catalog entry while OvertureDB is disabled", async () => {
    queryClient.setQueryData(getCatalogStatusOptions().queryKey, catalogStatus({ enabled: false }));
    const { calls } = mockFetchRoutes({});
    renderWithQueryClient(CatalogEntryPage);
    expect(screen.getByText("Enable OvertureDB to browse the catalog.")).toBeInTheDocument();
    expect(calls).toEqual([]);
    expect(
      queryClient.getQueryData(
        getCatalogEntryOptions({ path: { media_type: "movie", entry_key: "tmdb-348" } }).queryKey,
      ),
    ).toBeUndefined();
  });

  it("offers to read a show's entry and its TMDB seasons again, then names the seasons", async () => {
    settingsState.load(appSettings({ tmdb_configured: true }));
    await navigate("/overturedb/shows/:entrySlug/art/:subtab", {
      params: { entrySlug: "tmdb-1396", subtab: "seasons" },
    });
    const outage = mockOutage({
      "/api/catalog/catalog/show/tmdb-1396": catalogDetail({
        entry_key: "tmdb-1396",
        entry: catalogEntry({
          media_type: "show",
          tmdb_id: 1396,
          seasons: [{ season_num: 2, poster_url: poster }],
        }),
      }),
      "/api/catalog/status": catalogStatus(),
    });
    renderWithQueryClient(CatalogEntryPage);
    await screen.findByRole("button", { name: "Retry catalog entry" });
    outage.restore();
    await retryEach("catalog entry");
    await screen.findByRole("button", { name: "Retry TMDB seasons" });

    mockFetchRoutes({
      "/api/tmdb/show/1396": {
        media_type: "show",
        tmdb_id: 1396,
        title: "Breaking Bad",
        existing_item_id: null,
        seasons: [{ season_num: 1, title: "The beginning", poster_url: null }],
      },
    });
    await retryEach("TMDB seasons");

    expect(await screen.findByText("The beginning")).toBeInTheDocument();
    expect(screen.getByText("Season 2")).toBeInTheDocument();
  });

  it("offers to read a collection's members again", async () => {
    settingsState.load(appSettings({ tmdb_configured: true }));
    await navigate("/overturedb/collections/:entrySlug/themes", {
      params: { entrySlug: "tmdb-10" },
    });
    const entry = catalogEntry({ media_type: "collection", tmdb_id: 10, title: "Star Wars" });
    const routes = {
      "/api/catalog/catalog/collection/tmdb-10": catalogDetail({ entry_key: "tmdb-10", entry }),
      "/api/themes/search": { results: [] },
    };
    mockFetchRoutes(routes);
    renderWithQueryClient(CatalogEntryPage);
    await screen.findByRole("button", { name: "Retry collection members" });

    mockFetchRoutes({
      ...routes,
      "/api/tmdb/collections/10": { tmdb_id: 10, title: "Star Wars", items: [] },
    });
    await retryEach("collection members");
  });

  it("says TMDB must be configured to list a collection's members", async () => {
    settingsState.load(appSettings({ tmdb_configured: false }));
    await navigate("/overturedb/collections/:entrySlug/themes", {
      params: { entrySlug: "tmdb-10" },
    });
    mockFetchRoutes({
      "/api/catalog/catalog/collection/tmdb-10": catalogDetail({
        entry_key: "tmdb-10",
        entry: catalogEntry({ media_type: "collection", tmdb_id: 10 }),
      }),
      "/api/themes/search": { results: [] },
    });
    renderWithQueryClient(CatalogEntryPage);

    expect(
      await screen.findByText("Configure TMDB to see this collection's members."),
    ).toBeInTheDocument();
  });

  it("clears each kind of art, and all of it, in the draft", async () => {
    await navigate("/overturedb/shows/:entrySlug/art/:subtab", {
      params: { entrySlug: "tvdb-81189", subtab: "poster" },
    });
    const detail = catalogDetail({
      entry_key: "tvdb-81189",
      entry: catalogEntry({
        media_type: "show",
        title: "Breaking Bad",
        tmdb_id: null,
        poster_url: poster,
        background_url: poster,
        seasons: [{ season_num: 1, poster_url: poster }],
      }),
    });
    const { calls } = mockFetchRoutes({
      "/api/catalog/catalog/show/tvdb-81189": detail,
      "/api/catalog/catalog/show/tvdb-81189/draft": detail,
    });
    renderWithQueryClient(CatalogEntryPage);
    const cleared = async (name: string, change: CatalogDraftUpdate) => {
      const clear = await screen.findByRole("button", { name });
      await waitFor(() => expect(clear).toBeEnabled());
      await fireEvent.click(clear);
      await waitFor(() =>
        expect(
          JSON.parse(String(calls.findLast((call) => call.init.method === "PUT")?.init.body)),
        ).toEqual(change),
      );
    };
    await cleared("Clear background", { background_url: null });
    await cleared("Clear seasons", { seasons: [] });
    await cleared("Clear all art", { poster_url: null, background_url: null, seasons: [] });

    await fireEvent.click(screen.getByRole("tab", { name: "Background" }));
    await expect.poll(() => route.pathname).toBe("/overturedb/shows/tvdb-81189/art/background");
    await fireEvent.click(screen.getByRole("button", { name: "Open database record" }));
    expect(uiState.openPopup).toBe("database");
    uiState.closePopup();
  });

  it("clears a movie's art without seasons, and refuses a dropped file", async () => {
    const { calls } = server(
      catalogDetail({ entry: catalogEntry({ poster_url: poster, seasons: null }) }),
    );
    renderWithQueryClient(CatalogEntryPage);
    await fireEvent.click(await screen.findByRole("button", { name: "Clear all art" }));
    await waitFor(() =>
      expect(calls.find((call) => call.init.method === "PUT")?.init.body).toBe(
        JSON.stringify({ poster_url: null, background_url: null }),
      ),
    );
    // OvertureDB stores links, not files.
    await fireEvent.drop(document.body, {
      dataTransfer: {
        files: [new File(["jpeg"], "a.jpg", { type: "image/jpeg" })],
        types: ["Files"],
        getData: () => "",
      },
    });
    expect(
      notificationState.toasts.some((toast) => toast.message === "Drop a link to an image"),
    ).toBe(true);
  });

  it("gives a season its poster in an entry that lists none, and flags a title without a theme", async () => {
    await navigate("/overturedb/shows/:entrySlug/art/seasons/:seasonNum", {
      params: { entrySlug: "tvdb-81189", seasonNum: "1" },
    });
    const detail = catalogDetail({
      entry_key: "tvdb-81189",
      entry: catalogEntry({ media_type: "show", tmdb_id: null, seasons: null }),
    });
    let refuse = false;
    const { calls } = mockFetchRoutes({
      "/api/catalog/catalog/show/tvdb-81189": detail,
      "/api/catalog/catalog/show/tvdb-81189/draft": () =>
        refuse ? Response.json({ detail: "Locked" }, { status: 409 }) : Response.json(detail),
      "/api/themes/search": { results: [] },
    });
    renderWithQueryClient(CatalogEntryPage);
    await screen.findByText("Season 1");
    await fireEvent.paste(document.body, { clipboardData: { files: [], getData: () => poster } });
    await waitFor(() =>
      expect(calls.find((call) => call.init.method === "PUT")?.init.body).toBe(
        JSON.stringify({ seasons: [{ season_num: 1, poster_url: poster }] }),
      ),
    );

    refuse = true;
    await navigate("/overturedb/shows/:entrySlug/themes", { params: { entrySlug: "tvdb-81189" } });
    await fireEvent.click(await screen.findByRole("button", { name: "No theme" }));
    await waitFor(() =>
      expect(notificationState.toasts.some((toast) => toast.message === "Locked")).toBe(true),
    );
  });
});
