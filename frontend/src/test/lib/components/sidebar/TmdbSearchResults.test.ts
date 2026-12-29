import { fireEvent, screen, waitFor } from "@testing-library/svelte";
import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  getCatalogStatusOptions,
  listCatalogEntriesOptions,
  listCollectionsOptions,
} from "../../../../generated/rest/@tanstack/svelte-query.gen";
import Sidebar from "../../../../lib/components/sidebar/Sidebar.svelte";
import { queryClient } from "../../../../lib/rest/queryClient";
import { navigate, route, searchText } from "../../../../lib/router/routes";
import { filterState } from "../../../../lib/stores/filterState.svelte";
import { settingsState } from "../../../../lib/stores/settingsState.svelte";
import { sidebarState } from "../../../../lib/stores/sidebarState.svelte";
import { uiState } from "../../../../lib/stores/uiState.svelte";
import { mockFetchRoutes, mockOutage } from "../../../helpers/fetch";
import {
  appSettings,
  catalogRow,
  catalogStatus,
  collection,
  mediaSummary,
  tmdbResult,
  tmdbCollectionResult,
} from "../../../helpers/fixtures";
import { renderWithQueryClient, retryEach } from "../../../helpers/render";

const found = (...results: unknown[]) => ({ results, matched: null });

/** The row a badge or button belongs to. */
const rowOf = (name: string) =>
  screen.getByRole("button", { name }).closest(".sidebar-item") as HTMLElement;

describe("TmdbSearchResults", () => {
  beforeEach(async () => {
    queryClient.clear();
    settingsState.load(appSettings({ tmdb_configured: true, overturedb_browse: true }));
    filterState.clear();
    queryClient.setQueryData(getCatalogStatusOptions().queryKey, catalogStatus());
    queryClient.setQueryData(listCollectionsOptions().queryKey, [
      collection({ id: 8, title: "Saga", tmdb_collection_id: 10 }),
    ]);
    await navigate("/movies", { replace: true });
    uiState.followSection();
    uiState.searchField = "tmdb";
    uiState.searchQuery = "film";
  });

  it("auto-advances through the titles and collections found", async () => {
    mockFetchRoutes({
      "/api/tmdb/search": found(
        tmdbResult(1),
        tmdbResult(3),
        tmdbCollectionResult(10),
        tmdbCollectionResult(11),
      ),
    });
    renderWithQueryClient(Sidebar, {
      movies: [
        mediaSummary({ id: 30, title: "Stored", tmdb_id: 3 }),
        mediaSummary({ id: 31, title: "Unmatched", tmdb_id: null }),
      ],
    });
    await screen.findByRole("button", { name: "Select Film 1" });
    // Of the collections, only the library's own has a page to move to.
    expect(sidebarState.records.map(({ key }) => key)).toEqual([
      "collection:8",
      "tmdb:movie:1",
      "item:30",
    ]);
  });

  it("offers no theme for a collection where no server keeps one", async () => {
    settingsState.load(
      appSettings({ tmdb_configured: true, collection_themes_unavailable: "Emby keeps none" }),
    );
    mockFetchRoutes({ "/api/tmdb/search": found(tmdbResult(1), tmdbCollectionResult(10)) });
    renderWithQueryClient(Sidebar);
    expect(await screen.findByRole("button", { name: /themes for Film 1/ })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /art for Collection: Saga 10/ })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /themes for Collection/ })).toBeNull();
  });

  it("marks and opens a result the library held when the search ran", async () => {
    mockFetchRoutes({ "/api/tmdb/search": found(tmdbResult(2, { existing_item_id: 20 })) });
    renderWithQueryClient(Sidebar);
    await fireEvent.click(await screen.findByRole("button", { name: "Select Film 2" }));
    await expect.poll(() => route.pathname).toBe("/movies/20-film-2");
    await waitFor(() => expect(rowOf("Select Film 2")).toHaveClass("active"));
  });

  it("opens what the catalog holds as its entry, and lists it to advance through", async () => {
    queryClient.setQueryData(
      listCatalogEntriesOptions({ query: { media_type: "movie" } }).queryKey,
      [
        catalogRow({ entry_key: "tmdb-1", tmdb_id: 1, title: "Film 1" }),
        catalogRow({ entry_key: "imdb-tt1", tmdb_id: null, title: "Unmatched" }),
      ],
    );
    queryClient.setQueryData(
      listCatalogEntriesOptions({ query: { media_type: "collection", posters: "individual" } })
        .queryKey,
      [
        catalogRow({
          media_type: "collection",
          entry_key: "tmdb-10",
          tmdb_id: 10,
          title: "Saga 10",
        }),
      ],
    );
    mockFetchRoutes({ "/api/tmdb/search": found(tmdbResult(1), tmdbCollectionResult(10)) });
    await navigate("/overturedb/movies");
    uiState.followSection();
    uiState.searchField = "tmdb";
    uiState.searchQuery = "film";
    const view = renderWithQueryClient(Sidebar);
    await screen.findByRole("button", { name: "Select Film 1" });
    expect(sidebarState.records.map(({ key }) => key)).toEqual(["catalog:movie:tmdb-1"]);
    view.unmount();

    await navigate("/overturedb/collections");
    uiState.followSection();
    uiState.searchField = "tmdb";
    uiState.searchQuery = "film";
    renderWithQueryClient(Sidebar);
    await fireEvent.click(
      await screen.findByRole("button", { name: "Open art for Collection: Saga 10" }),
    );
    await expect.poll(() => route.pathname).toBe("/overturedb/collections/tmdb-10/art/poster");
  });

  it("names whose titles it lists, or says that nobody was found", async () => {
    uiState.searchField = "tmdbPerson";
    let results: unknown = { results: [tmdbResult(1)], matched: "Ridley Scott" };
    mockFetchRoutes({ "/api/tmdb/search": () => Response.json(results) });
    renderWithQueryClient(Sidebar);
    expect(await screen.findByText("Ridley Scott")).toBeInTheDocument();

    results = { results: [], matched: "Ridley Scott" };
    uiState.searchQuery = "scott";
    expect(await screen.findByText("No TMDB results")).toBeInTheDocument();
    results = found();
    uiState.searchQuery = "nobody";
    expect(await screen.findByText("TMDB found no person for that")).toBeInTheDocument();
    uiState.searchField = "tmdb";
    expect(await screen.findByText("No TMDB results")).toBeInTheDocument();
  });

  it("offers to ask TMDB again, for the results and for a collection opened from them", async () => {
    const many = Array.from({ length: 40 }, (_, index) => index + 100);
    const answers = {
      "/api/tmdb/search": found(
        ...many.map((id) => tmdbResult(id)),
        ...many.map((id) => tmdbCollectionResult(id)),
      ),
      "/api/tmdb/collections/100": {
        tmdb_id: 100,
        title: "Saga 100",
        items: many.map((id) => tmdbResult(id)),
      },
    };
    let outage = mockOutage(answers);
    renderWithQueryClient(Sidebar);
    await screen.findByRole("button", { name: "Retry TMDB results" });
    outage.restore();
    await retryEach("TMDB results");
    const open = await screen.findByRole("button", { name: "Open Collection: Saga 100" });

    outage = mockOutage(answers);
    await fireEvent.click(open);
    await screen.findByRole("button", { name: "Retry TMDB collection" });
    outage.restore();
    await retryEach("TMDB collection");
    expect(await screen.findByRole("button", { name: "Select Film 100" })).toBeInTheDocument();

    // An address of a collection these results do not hold opens none.
    await navigate("/movies", { search: { tmdb_query: "film", tmdb_collection: "999" } });
    expect(await screen.findByRole("button", { name: "Open Collection: Saga 100" })).toBeVisible();
  });

  describe("of a stored title, a new one and a collection", () => {
    const stored = mediaSummary({ id: 1, title: "Film 1", tmdb_id: 1 });
    const newTitle = { name: "Select Film 2" };
    const openSaga = { name: "Open Collection: Saga 10" };

    beforeEach(() => {
      mockFetchRoutes({
        "/api/tmdb/search": found(
          tmdbResult(1, { existing_item_id: 1 }),
          tmdbResult(2),
          tmdbCollectionResult(10),
        ),
        "/api/tmdb/collections/10": { tmdb_id: 10, title: "Saga 10", items: [tmdbResult(3)] },
      });
    });

    it("lists them, and what the collection holds once it is opened", async () => {
      renderWithQueryClient(Sidebar, { movies: [stored] });
      expect(await screen.findByRole("button", { name: "Open art for Film 1" })).toBeVisible();
      expect(screen.getByRole("button", newTitle)).toBeVisible();
      expect(sidebarState.current).toBeNull();

      await fireEvent.click(screen.getByRole("button", openSaga));
      expect(await screen.findByRole("button", { name: "Select Film 3" })).toBeVisible();
      expect(screen.getByText("Saga 10")).toBeVisible();

      await fireEvent.click(screen.getByRole("button", { name: "Back to results" }));
      expect(await screen.findByRole("button", newTitle)).toBeVisible();
    });

    it("keeps the list's scroll position while they are scrolled", async () => {
      const { container } = renderWithQueryClient(Sidebar, { movies: [stored] });
      await screen.findByRole("button", newTitle);
      sessionStorage.setItem("overture_sidebar_scroll:library:movie:items", "400");
      vi.useFakeTimers();
      try {
        const results = container.querySelector(".sidebar-list")!;
        results.scrollTop = 0;
        await fireEvent.scroll(results);
        // Past the 200 ms a scroll waits before it is written.
        await vi.advanceTimersByTimeAsync(250);
      } finally {
        vi.useRealTimers();
      }
      expect(sessionStorage.getItem("overture_sidebar_scroll:library:movie:items")).toBe("400");
    });

    it("closes an opened collection, and forgets it in the URL, once the search changes", async () => {
      renderWithQueryClient(Sidebar, { movies: [stored] });
      await fireEvent.click(await screen.findByRole("button", openSaga));
      await waitFor(() => expect(searchText("tmdb_collection")).toBe("10"));

      uiState.searchQuery = "neo";

      await waitFor(() => expect(searchText("tmdb_collection")).toBeNull());
      expect(searchText("tmdb_query")).toBeNull();
    });

    it("keeps searching TMDB once the query is cleared", async () => {
      renderWithQueryClient(Sidebar, { movies: [stored] });
      await screen.findByRole("button", newTitle);

      await fireEvent.click(screen.getByRole("button", { name: "Clear search" }));

      expect(uiState.searchQuery).toBe("");
      expect(uiState.searchField).toBe("tmdb");
      expect(screen.getByLabelText("Search sidebar")).toHaveAttribute(
        "placeholder",
        "Search TMDB by title or ID...",
      );
      expect(sidebarState.current).toBeNull();
    });

    it.each([
      ["Select Film 2", "/movies/tmdb-2-film-2"],
      ["Open art for Film 2", "/movies/tmdb-2-film-2/art/poster"],
      ["Open themes for Film 2", "/movies/tmdb-2-film-2/themes"],
      ["Open art for Collection: Saga 10", "/collections/8-saga/art/poster"],
    ])("%s opens that page of the title or collection", async (name, path) => {
      uiState.mobileShowDetail = false;
      renderWithQueryClient(Sidebar, { movies: [stored] });
      await fireEvent.click(await screen.findByRole("button", { name }));
      await waitFor(() => expect(route.pathname).toBe(path));
      expect(uiState.mobileShowDetail).toBe(true);
    });

    it("offers a new collection of a TMDB collection the library lacks", async () => {
      queryClient.setQueryData(listCollectionsOptions().queryKey, []);
      renderWithQueryClient(Sidebar, { movies: [stored] });
      await fireEvent.click(
        await screen.findByRole("button", { name: "Open art for Collection: Saga 10" }),
      );
      await waitFor(() => expect(route.pathname).toBe("/collections/new"));
      expect(searchText("tmdb_id")).toBe("10");
    });

    it("shows a title stored after the search as its library row at once", async () => {
      const view = renderWithQueryClient(Sidebar, { movies: [stored] });
      const art = { name: "Open art for Film 2" };
      expect(await screen.findByRole("button", art)).toHaveAttribute("data-tone", "danger");

      // The first selection stores it; the cached search result still says it is new.
      const url = "https://image.tmdb.org/t/p/original/chosen.jpg";
      const chosen = mediaSummary({
        id: 2,
        title: "Film 2",
        tmdb_id: 2,
        art_status: "complete",
        assets: {
          poster: { url, preview_url: "https://image.tmdb.org/t/p/w342/chosen.jpg" },
        },
      });
      await view.rerender({ movies: [stored, chosen] });

      expect(await screen.findByRole("button", art)).toHaveAttribute("data-tone", "success");
      expect(
        screen.getByRole("link", { name: "Open poster for Film 2 in new tab" }),
      ).toHaveAttribute("href", url);
    });
  });
});
