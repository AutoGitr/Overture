import { fireEvent, screen, waitFor } from "@testing-library/svelte";
import { beforeEach, describe, expect, it } from "vitest";
import {
  getCatalogStatusOptions,
  listCatalogEntriesOptions,
  listCollectionsOptions,
} from "../../../../generated/rest/@tanstack/svelte-query.gen";
import type { TmdbItemResult } from "../../../../generated/rest/types.gen";
import Sidebar from "../../../../lib/components/sidebar/Sidebar.svelte";
import { queryClient } from "../../../../lib/rest/queryClient";
import { navigate, route } from "../../../../lib/router/routes";
import { filterState } from "../../../../lib/stores/filterState.svelte";
import { settingsState } from "../../../../lib/stores/settingsState.svelte";
import { advanceOrder, sidebarState } from "../../../../lib/stores/sidebarState.svelte";
import { uiState } from "../../../../lib/stores/uiState.svelte";
import { mockFetchRoutes, mockOutage } from "../../../helpers/fetch";
import {
  appSettings,
  catalogRow,
  catalogStatus,
  collection,
  mediaSummary,
} from "../../../helpers/fixtures";
import { renderWithQueryClient, retryEach } from "../../../helpers/render";

function title(tmdbId: number, overrides: Partial<TmdbItemResult> = {}): TmdbItemResult {
  return {
    kind: "item",
    media_type: "movie",
    tmdb_id: tmdbId,
    title: `Film ${tmdbId}`,
    year: 1979,
    poster_url: null,
    poster_preview_url: null,
    existing_item_id: null,
    catalog_entry_key: null,
    ...overrides,
  };
}
function saga(tmdbId: number) {
  return {
    kind: "collection",
    tmdb_id: tmdbId,
    title: `Saga ${tmdbId}`,
    poster_url: null,
    poster_preview_url: null,
  } as const;
}
const found = (...results: unknown[]) => ({ results, matched: null });

/** The row a badge or button belongs to. */
const rowOf = (name: string) =>
  screen.getByRole("button", { name }).closest(".sidebar-item") as HTMLElement;

describe("TmdbSearchResults", () => {
  beforeEach(async () => {
    queryClient.clear();
    settingsState.load(
      appSettings({ tmdb_configured: true, collections_supported: true, overturedb_browse: true }),
    );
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
        title(1),
        title(2, { existing_item_id: 20 }),
        title(3),
        saga(10),
        saga(11),
      ),
    });
    renderWithQueryClient(Sidebar, {
      movies: [
        mediaSummary({ id: 30, title: "Stored", tmdb_id: 3 }),
        mediaSummary({ id: 31, title: "Unmatched", tmdb_id: null }),
      ],
    });
    await screen.findByRole("button", { name: "Select Film 1" });
    expect(advanceOrder()).toEqual([
      { kind: "tmdb", tmdb_id: 1, title: "Film 1", media_type: "movie" },
      { kind: "item", id: 20 },
      { kind: "item", id: 30 },
    ]);
    // Of the collections, only the library's own has a page to move to.
    expect(sidebarState.searched?.records).toHaveLength(1);
  });

  it("marks and opens a result the library held when the search ran", async () => {
    mockFetchRoutes({ "/api/tmdb/search": found(title(2, { existing_item_id: 20 })) });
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
    mockFetchRoutes({ "/api/tmdb/search": found(title(1), saga(10)) });
    await navigate("/overturedb/movies");
    uiState.followSection();
    uiState.searchField = "tmdb";
    uiState.searchQuery = "film";
    const view = renderWithQueryClient(Sidebar);
    await screen.findByRole("button", { name: "Select Film 1" });
    expect(advanceOrder()).toEqual([]);
    expect(sidebarState.searched?.records).toHaveLength(1);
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
    let results: unknown = { results: [title(1)], matched: "Ridley Scott" };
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
      "/api/tmdb/search": found(...many.map((id) => title(id)), ...many.map((id) => saga(id))),
      "/api/tmdb/collections/100": {
        tmdb_id: 100,
        title: "Saga 100",
        items: many.map((id) => title(id)),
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
});
