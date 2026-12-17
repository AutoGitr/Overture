import { fireEvent, screen, waitFor, within } from "@testing-library/svelte";
import { beforeEach, describe, expect, it } from "vitest";
import {
  getCatalogStatusOptions,
  listCatalogEntriesOptions,
  searchTmdbOptions,
} from "../../../../generated/rest/@tanstack/svelte-query.gen";
import Sidebar from "../../../../lib/components/sidebar/Sidebar.svelte";
import FiltersPopup from "../../../../lib/popups/FiltersPopup.svelte";
import { queryClient } from "../../../../lib/rest/queryClient";
import { navigate, route } from "../../../../lib/router/routes";
import { settingsState } from "../../../../lib/stores/settingsState.svelte";
import { sidebarState } from "../../../../lib/stores/sidebarState.svelte";
import { uiState } from "../../../../lib/stores/uiState.svelte";
import { defaultCatalogFilters } from "../../../../lib/utils/sidebar/sidebarFilters";
import { appSettings, catalogRow, mediaSummary, catalogStatus } from "../../../helpers/fixtures";
import { mockFetchRoutes, mockOutage } from "../../../helpers/fetch";
import { renderWithQueryClient, retryEach } from "../../../helpers/render";
import { filterState } from "../../../../lib/stores/filterState.svelte";

const alien = catalogRow({
  poster_url: "https://image.tmdb.org/t/p/original/poster.jpg",
  poster_preview_url: "https://image.tmdb.org/t/p/w500/poster.jpg",
  has_draft: true,
  library_item_id: 1,
});
const arrival = catalogRow({
  entry_key: "imdb-tt2543164",
  title: "Arrival",
  tmdb_id: null,
  imdb_id: "tt2543164",
  year: 2016,
});

describe("catalog sidebar", () => {
  beforeEach(async () => {
    queryClient.clear();
    settingsState.load(appSettings());
    filterState.catalog = defaultCatalogFilters();
    uiState.searchQuery = "";
    uiState.searchField = "title";
    await navigate("/overturedb/movies");
    queryClient.setQueryData(getCatalogStatusOptions().queryKey, catalogStatus());
    queryClient.setQueryData(
      listCatalogEntriesOptions({ query: { media_type: "movie" } }).queryKey,
      [alien, arrival],
    );
    queryClient.setQueryData(
      listCatalogEntriesOptions({ query: { media_type: "show" } }).queryKey,
      [],
    );
    mockFetchRoutes({ "/api/library/libraries": [] });
  });
  it("shows full catalog rows and their previews, and opens entries and art or themes", async () => {
    const { container } = renderWithQueryClient(Sidebar, { movies: [mediaSummary()] });
    expect(await screen.findByRole("button", { name: "Select Arrival" })).toBeInTheDocument();
    await waitFor(() =>
      expect(
        container.querySelector(`img[src="${CSS.escape(alien.poster_preview_url!)}"]`),
      ).not.toBeNull(),
    );
    expect(screen.getByText("Draft")).toBeInTheDocument();
    expect(sidebarState.current).toBeNull();
    await fireEvent.click(screen.getByRole("button", { name: "Select Arrival" }));
    await waitFor(() => expect(route.pathname).toBe("/overturedb/movies/imdb-tt2543164"));
    await fireEvent.click(screen.getByRole("button", { name: "Open art for Alien" }));
    await waitFor(() => expect(route.pathname).toBe("/overturedb/movies/tmdb-348/art/poster"));
    await fireEvent.click(screen.getByRole("button", { name: "Open themes for Alien" }));
    await waitFor(() => expect(route.pathname).toBe("/overturedb/movies/tmdb-348/themes"));
  });
  it("offers catalog fields, filters drafts and library membership, and leaves library filters separate", async () => {
    renderWithQueryClient(Sidebar);
    await fireEvent.click(screen.getByRole("button", { name: "Choose search field" }));
    expect(screen.queryByRole("menuitemradio", { name: "Director" })).toBeNull();
    await fireEvent.click(screen.getByRole("menuitemradio", { name: "TMDB, TVDB or IMDb ID" }));
    await fireEvent.input(screen.getByLabelText("Search sidebar"), {
      target: { value: "tt2543164" },
    });
    expect(screen.getByRole("button", { name: "Select Arrival" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Select Alien" })).toBeNull();
    await fireEvent.click(screen.getByRole("button", { name: "Clear search" }));
    // eslint-disable-next-line unicorn/prefer-structured-clone -- structuredClone cannot copy a Svelte state proxy.
    const libraryFilters = JSON.parse(JSON.stringify(filterState.current));
    renderWithQueryClient(FiltersPopup);
    expect(screen.queryByText("Monitor status")).toBeNull();
    expect(screen.queryByRole("button", { name: "Run" })).toBeNull();
    await fireEvent.click(
      within(screen.getByRole("radiogroup", { name: "Has draft" })).getByRole("radio", {
        name: "Present",
      }),
    );
    await fireEvent.click(screen.getByRole("button", { name: "Apply filters" }));
    expect(screen.getByRole("button", { name: "Select Alien" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Select Arrival" })).toBeNull();
    expect(filterState.current).toEqual(libraryFilters);
  });
  it("lists catalog collections without a media server and stops listing a disabled catalog", async () => {
    queryClient.setQueryData(
      listCatalogEntriesOptions({ query: { media_type: "collection", posters: "individual" } })
        .queryKey,
      [
        catalogRow({
          media_type: "collection",
          entry_key: "tmdb-10",
          tmdb_id: 10,
          title: "Star Wars",
          library_collection_id: 12,
        }),
      ],
    );
    renderWithQueryClient(Sidebar);
    await fireEvent.click(screen.getByRole("button", { name: /^Collections \(/ }));
    expect(await screen.findByRole("button", { name: "Select Star Wars" })).toBeInTheDocument();
    await fireEvent.click(screen.getByRole("button", { name: "Select Star Wars" }));
    await waitFor(() => expect(route.pathname).toBe("/overturedb/collections/tmdb-10"));
    queryClient.setQueryData(getCatalogStatusOptions().queryKey, catalogStatus({ enabled: false }));
    // The catalog layout then returns to the library; the sidebar no longer lists entries.
    await waitFor(() =>
      expect(screen.queryByRole("button", { name: "Select Star Wars" })).toBeNull(),
    );
    expect(screen.queryByRole("radiogroup", { name: "Sidebar source" })).toBeNull();
  });
  it("searches TMDB, opening titles the catalog holds as their entries", async () => {
    settingsState.current.tmdb_configured = true;
    const result = (tmdbId: number, title: string) => ({
      kind: "item" as const,
      media_type: "movie" as const,
      tmdb_id: tmdbId,
      title,
      year: 1979,
      poster_url: null,
      poster_preview_url: null,
      existing_item_id: null,
      catalog_entry_key: null,
    });
    queryClient.setQueryData(
      searchTmdbOptions({ query: { media_type: "movie", query: "alien", by: "title" } }).queryKey,
      { results: [result(348, "Alien"), result(8077, "Alien 3")], matched: null },
    );
    renderWithQueryClient(Sidebar);
    await fireEvent.click(screen.getByRole("button", { name: "Choose search field" }));
    await fireEvent.click(screen.getByRole("menuitemradio", { name: "Title or ID" }));
    await fireEvent.input(screen.getByLabelText("Search sidebar"), { target: { value: "alien" } });

    await fireEvent.click(await screen.findByRole("button", { name: "Select Alien" }));
    await waitFor(() => expect(route.pathname).toBe("/overturedb/movies/tmdb-348"));
    // A title the catalog lacks opens in the library, where its choices become a contribution.
    await fireEvent.click(screen.getByRole("button", { name: "Select Alien 3" }));
    await waitFor(() => expect(route.pathname).toBe("/movies/tmdb-8077-alien-3"));
  });

  it("reads the catalog again after a failure, and fetches an entry before it opens", async () => {
    queryClient.clear();
    queryClient.setQueryData(getCatalogStatusOptions().queryKey, catalogStatus());
    const outage = mockOutage({
      "/api/catalog/catalog": Array.from({ length: 60 }, (_, index) =>
        catalogRow({ entry_key: `tmdb-${index}`, tmdb_id: index, title: `Film ${index}` }),
      ),
    });
    renderWithQueryClient(Sidebar);
    await screen.findByRole("button", { name: "Retry catalog" });
    outage.restore();
    await retryEach("catalog");
    const { calls } = mockFetchRoutes({});
    await fireEvent.focusIn(await screen.findByRole("button", { name: "Select Film 0" }));
    await waitFor(() =>
      expect(calls.some((call) => call.url === "/api/catalog/catalog/movie/tmdb-0")).toBe(true),
    );
  });
});
