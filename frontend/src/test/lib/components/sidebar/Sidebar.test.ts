import { QueryClient } from "@tanstack/svelte-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/svelte";
import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  getItemOptions,
  getTmdbCollectionOptions,
  listCollectionGroupsOptions,
  listCollectionsOptions,
  searchTmdbOptions,
} from "../../../../generated/rest/@tanstack/svelte-query.gen";
import { artSourcesOptions } from "../../../../lib/features/itemPrefetch";
import { queryClient } from "../../../../lib/rest/queryClient";
import { navigate, route, searchText } from "../../../../lib/router/routes";
import { settingsState } from "../../../../lib/stores/settingsState.svelte";
import { sidebarState } from "../../../../lib/stores/sidebarState.svelte";
import { uiState } from "../../../../lib/stores/uiState.svelte";
import {
  appSettings,
  assetFile,
  collection,
  mediaItem,
  mediaServers,
} from "../../../helpers/fixtures";
import { mockFetchRoutes, mockOutage } from "../../../helpers/fetch";
import { renderWithQueryClient, retryEach } from "../../../helpers/render";
import Sidebar from "../../../../lib/components/sidebar/Sidebar.svelte";
import SidebarHarness from "../../../helpers/SidebarHarness.svelte";
import { filterState } from "../../../../lib/stores/filterState.svelte";

const movie = mediaItem({
  id: 1,
  title: "Alien",
  media_type: "movie",
});

const show = mediaItem({
  id: 2,
  title: "Twin Peaks",
  media_type: "show",
});

describe("Sidebar", () => {
  let client: QueryClient;

  beforeEach(async () => {
    client = new QueryClient({
      defaultOptions: {
        queries: {
          staleTime: Infinity,
        },
      },
    });
    client.setQueryData(listCollectionsOptions().queryKey, [
      collection({
        id: 1,
        title: "Action",
      }),
    ]);
    uiState.closePopup();
    uiState.mobileShowDetail = false;
    uiState.setCollectionListing("groups");
    await navigate("/movies", { replace: true });
    uiState.searchQuery = "";
    filterState.clear();
    settingsState.load(
      appSettings({
        workflow: "art",
        media_servers: [],
        collections_supported: false,
      }),
    );
  });

  it("hides grouped collections until the group is opened and keeps that group while opening art", async () => {
    client.setQueryData(listCollectionsOptions().queryKey, [
      collection({ id: 1, title: "Saga", collection_group: "Weekend", art_status: "complete" }),
      collection({ id: 2, title: "Elsewhere", collection_group: "Films" }),
    ]);
    await navigate("/collections");
    render(SidebarHarness, { props: { client, movies: [movie] } });
    // Every collection is in a group, so the top level lists groups alone.
    expect(await screen.findByRole("button", { name: "Open group Weekend" })).toBeVisible();
    expect(screen.getByRole("button", { name: "Open group Films" })).toBeVisible();
    expect(screen.queryByRole("button", { name: "Select collection Saga" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Select collection Elsewhere" })).toBeNull();
    await fireEvent.click(screen.getByRole("button", { name: "Open group Weekend" }));
    expect(await screen.findByRole("button", { name: "Select collection Saga" })).toBeVisible();
    expect(screen.queryByRole("button", { name: "Select collection Elsewhere" })).toBeNull();
    const art = screen.getByRole("button", { name: "Open art for Saga" });
    expect(art).toHaveAttribute("data-status", "success");
    await fireEvent.click(art);
    await waitFor(() => expect(route.pathname).toBe("/collections/1-saga/art/poster"));
    expect(screen.getByRole("button", { name: "Select collection Saga" })).toBeVisible();
    await fireEvent.click(screen.getByRole("button", { name: "Back to results" }));
    expect(await screen.findByRole("button", { name: "Open group Weekend" })).toBeVisible();
    expect(screen.queryByRole("button", { name: "Select collection Saga" })).toBeNull();
  });

  it("lists every group, empty ones too, and Unmanaged only while it holds collections", async () => {
    client.setQueryData(listCollectionsOptions().queryKey, [
      collection({ id: 1, title: "Saga", collection_group: "Weekend", kind: "smart" }),
    ]);
    client.setQueryData(
      listCollectionGroupsOptions().queryKey,
      ["Empty", "Weekend"].map((name) => ({ name, set: null })),
    );
    await navigate("/collections");
    render(SidebarHarness, { props: { client, movies: [movie] } });
    expect(await screen.findByRole("button", { name: "Open group Empty" })).toBeVisible();
    expect(screen.getByRole("button", { name: "Open group Weekend" })).toBeVisible();
    expect(screen.queryByRole("button", { name: "Open group Unmanaged" })).toBeNull();
    await fireEvent.click(screen.getByRole("button", { name: "Open group Weekend" }));
    expect(await screen.findByText("Smart collection")).toBeInTheDocument();
  });

  it.each([
    ["plex", true],
    ["emby", false],
  ] as const)(
    "shows collection art badges, and theme badges unless on Emby (%s)",
    async (server, themes) => {
      settingsState.load(
        appSettings({
          media_servers: mediaServers(server),
          collections_supported: true,
          collection_themes_unavailable: themes ? null : "Emby keeps no collection themes",
        }),
      );
      client.setQueryData(listCollectionsOptions().queryKey, [
        collection({ id: 1, title: "Saga" }),
      ]);
      // The flat list shows each collection's row without opening its group.
      uiState.setCollectionListing("collections");
      await navigate("/collections");
      render(SidebarHarness, { props: { client } });
      expect(await screen.findByRole("button", { name: "Open art for Saga" })).toBeVisible();
      expect(!!screen.queryByRole("button", { name: "Open themes for Saga" })).toBe(themes);
    },
  );

  it("remembers the scroll position of each tab separately", async () => {
    vi.useFakeTimers();
    try {
      const movies = Array.from({ length: 40 }, (_, index) =>
        mediaItem({ id: index + 10, title: `Movie ${index}` }),
      );
      const { container } = render(SidebarHarness, {
        props: { client, movies, totalMovies: movies.length, shows: [show], totalShows: 1 },
      });
      const list = container.querySelector(".sidebar-list")!;
      const viewport = list.querySelector<HTMLElement>("[data-virtual-viewport]") ?? list;
      viewport.scrollTop = 400;
      await fireEvent.scroll(viewport);
      vi.advanceTimersByTime(250);

      expect(sessionStorage.getItem("overture_sidebar_scroll:library:movie:items")).toBe("400");
      expect(sessionStorage.getItem("overture_sidebar_scroll:library:show:items")).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it("shares every filtered result with assets, including virtualized rows and search fields", async () => {
    const movies = Array.from({ length: 80 }, (_, index) =>
      mediaItem({
        id: index + 10,
        title: `Movie ${index}`,
        directors: index % 2 === 0 ? ["Terry Gilliam", "Ridley Scott"] : ["Other"],
        monitored: index % 3 === 0,
      }),
    );
    const { unmount } = render(SidebarHarness, {
      props: { client, movies, totalMovies: movies.length, shows: [show], totalShows: 1 },
    });
    await waitFor(() => expect(sidebarState.current?.itemIds).toHaveLength(80));
    filterState.current.monitored = "unmonitored";
    await fireEvent.click(screen.getByRole("button", { name: "Choose search field" }));
    await fireEvent.click(screen.getByRole("menuitemradio", { name: "Director" }));
    expect(screen.getByLabelText("Search sidebar")).toHaveFocus();
    await fireEvent.input(screen.getByLabelText("Search sidebar"), { target: { value: "Ridley" } });
    const expected = movies.filter(
      (item) => !item.monitored && item.directors.includes("Ridley Scott"),
    );
    await waitFor(() =>
      expect(sidebarState.current?.itemIds.toSorted((a, b) => a - b)).toEqual(
        expected.map((item) => item.id).toSorted((a, b) => a - b),
      ),
    );
    await fireEvent.click(screen.getByRole("button", { name: /Shows/ }));
    await waitFor(() => expect(sidebarState.current).toEqual({ type: "show", itemIds: [show.id] }));
    unmount();
    expect(sidebarState.current).toBeNull();
  });

  it("keeps the rendered search input in uiState and clears it on tab switch", async () => {
    render(SidebarHarness, {
      props: { client, movies: [movie], totalMovies: 1, totalShows: 1, shows: [show] },
    });

    const search = screen.getByLabelText("Search sidebar");
    await fireEvent.input(search, { target: { value: "Alien" } });
    uiState.mobileShowDetail = true;

    expect(uiState.searchQuery).toBe("Alien");
    expect(search).toHaveValue("Alien");

    await fireEvent.click(screen.getByRole("button", { name: /Shows/ }));

    await waitFor(() => expect(uiState.sidebarTab).toBe("show"));
    expect(uiState.sidebarMode).toBe("items");
    expect(uiState.searchQuery).toBe("");
    expect(screen.getByLabelText("Search sidebar")).toHaveValue("");
    expect(route.pathname).toBe("/shows");
    expect(uiState.mobileShowDetail).toBe(false);
  });

  it("defers poster requests until a virtual row remains visible", async () => {
    const { container } = render(SidebarHarness, {
      props: {
        client,
        movies: [mediaItem({ ...movie, server_item_id: "plex-1", server_poster_version: "v1" })],
        totalMovies: 1,
      },
    });

    expect(container.querySelector(":scope .item-poster img")).not.toBeInTheDocument();
    await waitFor(() => {
      const poster = container.querySelector(":scope .item-poster img");
      expect(poster).toHaveAttribute("loading", "eager");
      expect(poster).toHaveAttribute(
        "src",
        "/api/library/items/1/provider-art?type=poster&t=v1&size=display",
      );
    });
  });

  it("keeps the library search field when clearing its text", async () => {
    render(SidebarHarness, { props: { client, movies: [movie], totalMovies: 1 } });
    await fireEvent.click(screen.getByRole("button", { name: "Choose search field" }));
    await fireEvent.click(screen.getByRole("menuitemradio", { name: "Director" }));
    await fireEvent.input(screen.getByLabelText("Search sidebar"), {
      target: { value: "Ridley" },
    });

    await fireEvent.click(screen.getByRole("button", { name: "Clear search" }));

    expect(uiState.searchQuery).toBe("");
    expect(uiState.searchField).toBe("director");
    expect(screen.getByLabelText("Search sidebar")).toHaveValue("");
    expect(screen.getByLabelText("Search sidebar")).toHaveFocus();
    expect(screen.queryByRole("button", { name: "Clear search" })).toBeNull();
  });

  it("clears search when switching into collections mode", async () => {
    settingsState.load(
      appSettings({
        workflow: "art",
        media_servers: mediaServers("plex"),
        collections_supported: true,
      }),
    );
    uiState.setCollectionListing("collections");
    render(SidebarHarness, {
      props: { client, movies: [movie], totalMovies: 1, totalShows: 1, shows: [show] },
    });

    await fireEvent.input(screen.getByLabelText("Search sidebar"), {
      target: { value: "Action" },
    });
    await fireEvent.click(screen.getByRole("button", { name: /^(Collections|Groups) \(/ }));

    await waitFor(() => expect(uiState.sidebarMode).toBe("collections"));
    expect(sidebarState.current).toBeNull();
    expect(uiState.searchQuery).toBe("");
    expect(screen.getByLabelText("Search sidebar")).toHaveValue("");
    await waitFor(() => {
      expect(screen.getByText("Action")).toBeInTheDocument();
    });
  });

  it("marks the row of the item the URL opens", async () => {
    const { container } = render(SidebarHarness, {
      props: { client, movies: [movie], totalMovies: 1, totalShows: 1, shows: [show] },
    });
    expect(container.querySelector(":scope .sidebar-item.active")).toBeNull();

    await navigate("/movies/:itemSlug", { params: { itemSlug: "1-alien" } });

    await waitFor(() =>
      expect(container.querySelector(":scope .sidebar-item.active")).toHaveTextContent("Alien"),
    );
  });

  it("reveals an item that is already open behind the mobile sidebar", async () => {
    await navigate("/movies/:itemSlug", {
      params: { itemSlug: "1-alien" },
      replace: true,
    });
    uiState.mobileShowDetail = false;

    render(SidebarHarness, {
      props: { client, movies: [movie], totalMovies: 1, totalShows: 1, shows: [show] },
    });

    await fireEvent.click(screen.getByRole("button", { name: "Select Alien" }));

    expect(uiState.mobileShowDetail).toBe(true);
  });

  it("opens filters from the labelled icon button", async () => {
    render(SidebarHarness, {
      props: { client, movies: [movie], totalMovies: 1, totalShows: 1, shows: [show] },
    });

    await fireEvent.click(screen.getByLabelText("Open filters"));

    expect(uiState.openPopup).toBe("filters");
  });

  it("opens an item when clicking the item button", async () => {
    render(SidebarHarness, {
      props: { client, movies: [movie], totalMovies: 1, totalShows: 1, shows: [show] },
    });

    uiState.mobileShowDetail = false;
    await fireEvent.click(screen.getByRole("button", { name: "Select Alien" }));

    expect(uiState.mobileShowDetail).toBe(true);
  });

  it("fetches a row's item once the pointer rests on it or focus reaches it", async () => {
    render(SidebarHarness, { props: { client, movies: [movie], totalMovies: 1 } });
    const button = await screen.findByRole("button", { name: "Select Alien" });
    const row = button.closest(".sidebar-item");
    if (!row) throw new Error("The row has no sidebar-item element");
    const query = vi.spyOn(queryClient, "query").mockResolvedValue(movie);
    const itemKey = getItemOptions({ path: { item_id: 1 } }).queryKey;
    const posterSourcesKey = artSourcesOptions(1, "poster", null).queryKey;
    vi.useFakeTimers();
    try {
      // Sweeping across the row fetches nothing.
      await fireEvent.pointerEnter(row);
      await fireEvent.pointerLeave(row);
      await vi.advanceTimersByTimeAsync(500);
      expect(query).not.toHaveBeenCalled();

      await fireEvent.pointerEnter(row);
      await vi.advanceTimersByTimeAsync(500);
      expect(query).toHaveBeenCalledWith(expect.objectContaining({ queryKey: itemKey }));
      // The art workflow opens an item on its poster, whose candidates load slowest.
      expect(query).toHaveBeenCalledWith(expect.objectContaining({ queryKey: posterSourcesKey }));

      query.mockClear();
      await fireEvent.focusIn(button);
      expect(query).toHaveBeenCalledWith(expect.objectContaining({ queryKey: itemKey }));
    } finally {
      vi.useRealTimers();
      query.mockRestore();
    }
  });

  it("fetches nothing for a row that leaves the list while the pointer rests on it", async () => {
    const view = render(SidebarHarness, { props: { client, movies: [movie], totalMovies: 1 } });
    const button = await screen.findByRole("button", { name: "Select Alien" });
    const query = vi.spyOn(queryClient, "query").mockResolvedValue(movie);
    vi.useFakeTimers();
    try {
      await fireEvent.pointerEnter(button.closest(".sidebar-item") as HTMLElement);
      await view.rerender({ client, movies: [], totalMovies: 0 });
      await vi.advanceTimersByTimeAsync(500);
      expect(query).not.toHaveBeenCalled();
    } finally {
      vi.useRealTimers();
      query.mockRestore();
    }
  });

  it("opens art when clicking the art badge", async () => {
    render(SidebarHarness, {
      props: { client, movies: [movie], totalMovies: 1, totalShows: 1, shows: [show] },
    });

    uiState.mobileShowDetail = false;
    const artButton = screen.getByRole("button", { name: "Open art for Alien" });
    await fireEvent.click(artButton);

    expect(uiState.mobileShowDetail).toBe(true);
  });

  it("renders poster link for local and media server art, but shows placeholder when only remote poster_url exists", async () => {
    // 1. Local image has highest priority
    const { unmount: unmount1 } = render(SidebarHarness, {
      props: {
        client,
        movies: [
          mediaItem({
            ...movie,
            server_item_id: "plex-1",
            assets: {
              poster: { file: assetFile("hash123"), url: "https://remote.test/poster.jpg" },
            },
          }),
        ],
        totalMovies: 1,
      },
    });

    let posterLink = screen.getByRole("link", { name: "Open poster for Alien in new tab" });
    expect(posterLink).toHaveAttribute("target", "_blank");
    expect(posterLink).toHaveAttribute("rel", "noopener noreferrer");
    expect(posterLink.getAttribute("href")).toContain("/api/library/items/1/local-image/poster");
    unmount1();

    // 2. Media server has second priority when no local poster
    const { unmount: unmount2 } = render(SidebarHarness, {
      props: {
        client,
        movies: [
          mediaItem({
            ...movie,
            server_item_id: "plex-1",
            server_poster_version: "v1",
            assets: { poster: { file: null, url: "https://remote.test/poster.jpg" } },
          }),
        ],
        totalMovies: 1,
      },
    });

    posterLink = screen.getByRole("link", { name: "Open poster for Alien in new tab" });
    expect(posterLink.getAttribute("href")).toContain(
      "/api/library/items/1/provider-art?type=poster",
    );
    unmount2();

    // 3. When neither local nor media server exists, only remote URL is present:
    // Sidebar should NOT link to remote poster and should render a placeholder instead
    render(SidebarHarness, {
      props: {
        client,
        movies: [
          mediaItem({
            ...movie,
            folder_path: "/movies/Alien",
            server_item_id: null,
            assets: { poster: { file: null, url: "https://remote.test/poster.jpg" } },
          }),
        ],
        totalMovies: 1,
      },
    });

    expect(
      screen.queryByRole("link", { name: "Open poster for Alien in new tab" }),
    ).not.toBeInTheDocument();
  });

  it("preserves rendered poster image elements without flashing when an item leaves the filtered list", async () => {
    const movie1 = mediaItem({
      id: 10,
      title: "Movie 1",
      media_type: "movie",
      server_item_id: "p1",
      server_poster_version: "p1",
    });
    const movie2 = mediaItem({
      id: 20,
      title: "Movie 2",
      media_type: "movie",
      server_item_id: "p2",
      server_poster_version: "p2",
    });
    const movie3 = mediaItem({
      id: 30,
      title: "Movie 3",
      media_type: "movie",
      server_item_id: "p3",
      server_poster_version: "p3",
    });

    filterState.current.art = "incomplete";
    const movies = [movie1, movie2, movie3];

    const { container, rerender } = render(SidebarHarness, {
      props: {
        client,
        movies,
        totalMovies: 3,
      },
    });

    await waitFor(() => {
      const imgs = container.querySelectorAll(":scope .item-poster img");
      expect(imgs).toHaveLength(3);
    });

    const initialImgs = [...container.querySelectorAll(":scope .item-poster img")];

    // Complete movie 1 so it leaves the filtered list (simulating artwork auto-advance completion)
    const completedMovie1 = mediaItem({
      ...movie1,
      art_status: "complete",
      assets: {
        poster: { url: "https://example.com/poster.jpg", file: assetFile("hash1") },
        background: { url: "https://example.com/bg.jpg", file: assetFile("bghash1") },
      },
    });

    await rerender({ movies: [completedMovie1, movie2, movie3], totalMovies: 3 });

    // Movie 2 and Movie 3 should immediately retain their rendered img elements without flashing to placeholders
    const posterEls = [...container.querySelectorAll(".item-poster")];
    expect(posterEls).toHaveLength(2);

    const movie2Img = posterEls[0]?.querySelector("img");
    const movie3Img = posterEls[1]?.querySelector("img");

    expect(movie2Img).toBe(initialImgs[1]);
    expect(movie3Img).toBe(initialImgs[2]);
  });

  it("opens a title's themes, whose sources it fetches first in a themes workflow", async () => {
    settingsState.load(appSettings({ workflow: "themes" }));
    render(SidebarHarness, { props: { client, movies: [movie], totalMovies: 1 } });
    const query = vi.spyOn(queryClient, "query").mockResolvedValue(movie);
    const themes = await screen.findByRole("button", { name: "Open themes for Alien" });
    await fireEvent.focusIn(themes);
    expect(query).not.toHaveBeenCalledWith(
      expect.objectContaining({ queryKey: artSourcesOptions(1, "poster", null).queryKey }),
    );
    query.mockRestore();
    await fireEvent.click(themes);
    await waitFor(() => expect(route.pathname).toBe("/movies/1-alien/themes"));
  });

  it("opens a collection, its themes and a new one, each row's details fetched first", async () => {
    settingsState.load(
      appSettings({ media_servers: mediaServers("plex"), collections_supported: true }),
    );
    const { calls } = mockFetchRoutes({});
    const many = Array.from({ length: 60 }, (_, index) =>
      collection({ id: index + 1, title: `Saga ${String(index).padStart(2, "0")}` }),
    );
    client.setQueryData(listCollectionsOptions().queryKey, many);
    client.setQueryData(listCollectionGroupsOptions().queryKey, []);
    uiState.setCollectionListing("collections");
    await navigate("/collections");
    render(SidebarHarness, { props: { client } });
    const select = await screen.findByRole("button", { name: "Select collection Saga 00" });
    await fireEvent.focusIn(select);
    await waitFor(() => expect(calls.some((call) => call.url === "/api/collections/1")).toBe(true));
    await fireEvent.click(select);
    await waitFor(() => expect(route.pathname).toBe("/collections/1-saga-00"));
    await fireEvent.click(screen.getByRole("button", { name: "Open themes for Saga 00" }));
    await waitFor(() => expect(route.pathname).toBe("/collections/1-saga-00/themes"));
    await fireEvent.click(screen.getByRole("button", { name: "Create collection" }));
    await waitFor(() => expect(route.pathname).toBe("/collections/new"));
  });

  it("reads the collections again after a failure, then counts their groups", async () => {
    settingsState.load(
      appSettings({ media_servers: mediaServers("plex"), collections_supported: true }),
    );
    const outage = mockOutage({
      "/api/collections": [collection({ id: 1, title: "Saga", collection_group: "Weekend" })],
      "/api/collection-groups": [{ name: "Weekend", set: null }],
    });
    queryClient.clear();
    for (const listing of ["collections", "groups"] as const) {
      uiState.setCollectionListing(listing);
      await navigate("/collections");
      const view = renderWithQueryClient(Sidebar);
      expect(await screen.findByText("Collections unavailable")).toBeInTheDocument();
      view.unmount();
    }
    renderWithQueryClient(Sidebar);
    await screen.findByRole("button", { name: "Retry collections" });
    outage.restore();
    await retryEach("collections");
    expect(await screen.findByRole("button", { name: "Open group Weekend" })).toBeVisible();
  });

  it("returns from a group's own page to every group", async () => {
    client.setQueryData(listCollectionGroupsOptions().queryKey, [{ name: "Weekend", set: null }]);
    client.setQueryData(listCollectionsOptions().queryKey, [
      collection({ id: 1, title: "Saga", collection_group: "Weekend" }),
    ]);
    await navigate("/collections/groups/:groupName", { params: { groupName: "Weekend" } });
    render(SidebarHarness, { props: { client } });
    await fireEvent.click(await screen.findByRole("button", { name: "Back to results" }));
    await waitFor(() => expect(route.pathname).toBe("/collections"));
  });

  it("waits for titles that are still loading", () => {
    const view = render(SidebarHarness, { props: { client, loading: true } });
    expect(view.container.querySelector(":scope .sidebar-list .animate-spin")).toBeInTheDocument();
  });

  it("sorts the list, and puts the filters of the list shown back", async () => {
    filterState.current.art = "complete";
    render(SidebarHarness, { props: { client, movies: [movie], totalMovies: 1 } });
    await fireEvent.click(screen.getByRole("button", { name: "Reset filters" }));
    expect(filterState.current.art).toBe("all");

    await fireEvent.click(screen.getByRole("button", { name: "Choose sort order" }));
    await fireEvent.click(screen.getByRole("menuitemradio", { name: /^Year/ }));
    expect(localStorage.getItem("overture_sidebar_sort_movie")).toContain("year");

    uiState.searchField = "tmdb";
    filterState.tmdb.library = "present";
    await fireEvent.click(await screen.findByRole("button", { name: "Reset filters" }));
    expect(filterState.tmdb.library).toBe("all");
    uiState.searchField = "title";

    await navigate("/overturedb/movies");
    filterState.catalog.draft = "present";
    await fireEvent.click(await screen.findByRole("button", { name: "Reset filters" }));
    expect(filterState.catalog.draft).toBe("all");
    localStorage.clear();
  });
});

describe("Sidebar TMDB search", () => {
  let client: QueryClient;
  const stored = mediaItem({ id: 1, title: "The Matrix", media_type: "movie", tmdb_id: 603 });
  const tmdbItem = (tmdbId: number, title: string, existing: number | null = null) => ({
    kind: "item" as const,
    media_type: "movie" as const,
    tmdb_id: tmdbId,
    title,
    year: 2003,
    poster_url: null,
    poster_preview_url: null,
    existing_item_id: existing,
    catalog_entry_key: null,
  });

  beforeEach(async () => {
    client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity } } });
    client.setQueryData(
      searchTmdbOptions({ query: { media_type: "movie", query: "matrix", by: "title" } }).queryKey,
      {
        matched: null,
        results: [
          tmdbItem(603, "The Matrix", 1),
          tmdbItem(604, "The Matrix Reloaded"),
          {
            kind: "collection",
            tmdb_id: 2344,
            title: "The Matrix Collection",
            poster_url: null,
            poster_preview_url: null,
          },
        ],
      },
    );
    client.setQueryData(getTmdbCollectionOptions({ path: { collection_id: 2344 } }).queryKey, {
      tmdb_id: 2344,
      title: "The Matrix Collection",
      items: [tmdbItem(605, "The Matrix Revolutions")],
    });
    await navigate("/movies", { replace: true });
    settingsState.load(appSettings({ media_servers: [], collections_supported: false }));
    settingsState.current.tmdb_configured = true;
    filterState.clear();
    // Entering a section starts its search over, so the search follows it.
    uiState.followSection();
    uiState.searchField = "tmdb";
    uiState.searchQuery = "matrix";
  });

  it("lists stored items as rows, new titles, and collections that expand", async () => {
    render(SidebarHarness, { props: { client, movies: [stored], totalMovies: 1 } });

    expect(await screen.findByRole("button", { name: "Open art for The Matrix" })).toBeVisible();
    expect(screen.getByRole("button", { name: "Select The Matrix Reloaded" })).toBeVisible();
    expect(sidebarState.current).toBeNull();

    await fireEvent.click(
      screen.getByRole("button", { name: "Open Collection: The Matrix Collection" }),
    );
    expect(
      await screen.findByRole("button", { name: "Select The Matrix Revolutions" }),
    ).toBeVisible();
    expect(screen.getByText("The Matrix Collection")).toBeVisible();

    await fireEvent.click(screen.getByRole("button", { name: "Back to results" }));
    expect(await screen.findByRole("button", { name: "Select The Matrix Reloaded" })).toBeVisible();
  });

  it("keeps the list's scroll position while TMDB results are scrolled", async () => {
    const { container } = render(SidebarHarness, {
      props: { client, movies: [stored], totalMovies: 1 },
    });
    await screen.findByRole("button", { name: "Select The Matrix Reloaded" });
    sessionStorage.setItem("overture_sidebar_scroll:library:movie:items", "400");
    const results = container.querySelector<HTMLElement>(".sidebar-list")!;
    results.scrollTop = 0;
    await fireEvent.scroll(results);
    // Past the 200 ms a scroll waits before it is written.
    await new Promise((resolve) => {
      setTimeout(resolve, 250);
    });

    expect(sessionStorage.getItem("overture_sidebar_scroll:library:movie:items")).toBe("400");
  });

  it("closes an opened collection, and forgets it in the URL, once the search changes", async () => {
    render(SidebarHarness, { props: { client, movies: [stored], totalMovies: 1 } });
    await fireEvent.click(
      await screen.findByRole("button", { name: "Open Collection: The Matrix Collection" }),
    );
    await waitFor(() => expect(searchText("tmdb_collection")).toBe("2344"));

    uiState.searchQuery = "neo";

    await waitFor(() => expect(searchText("tmdb_collection")).toBeNull());
    expect(searchText("tmdb_query")).toBeNull();
  });

  it("keeps TMDB search active when clearing the query", async () => {
    render(SidebarHarness, { props: { client, movies: [stored], totalMovies: 1 } });
    await screen.findByRole("button", { name: "Select The Matrix Reloaded" });

    await fireEvent.click(screen.getByRole("button", { name: "Clear search" }));

    expect(uiState.searchQuery).toBe("");
    expect(uiState.searchField).toBe("tmdb");
    expect(screen.getByLabelText("Search sidebar")).toHaveAttribute(
      "placeholder",
      "Search TMDB by title or ID...",
    );
    expect(sidebarState.current).toBeNull();
  });

  it("opens a new title by its TMDB ID", async () => {
    render(SidebarHarness, { props: { client, movies: [stored], totalMovies: 1 } });

    await fireEvent.click(
      await screen.findByRole("button", { name: "Select The Matrix Reloaded" }),
    );

    await waitFor(() => expect(route.pathname).toBe("/movies/tmdb-604-the-matrix-reloaded"));
    expect(uiState.mobileShowDetail).toBe(true);
  });

  it.each([
    ["Open art for The Matrix Reloaded", "/movies/tmdb-604-the-matrix-reloaded/art/poster"],
    ["Open themes for The Matrix Reloaded", "/movies/tmdb-604-the-matrix-reloaded/themes"],
    ["Open art for Collection: The Matrix Collection", "/collections/8-matrix/art/poster"],
  ])("%s opens that page of the title or collection", async (name, path) => {
    client.setQueryData(listCollectionsOptions().queryKey, [
      collection({ id: 8, title: "Matrix", tmdb_collection_id: 2344 }),
    ]);
    render(SidebarHarness, { props: { client, movies: [stored], totalMovies: 1 } });

    await fireEvent.click(await screen.findByRole("button", { name }));

    await waitFor(() => expect(route.pathname).toBe(path));
  });

  it("offers a new collection of a TMDB collection the library lacks", async () => {
    client.setQueryData(listCollectionsOptions().queryKey, []);
    render(SidebarHarness, { props: { client, movies: [stored], totalMovies: 1 } });

    await fireEvent.click(
      await screen.findByRole("button", { name: "Open art for Collection: The Matrix Collection" }),
    );

    await waitFor(() => expect(route.pathname).toBe("/collections/new"));
    expect(searchText("tmdb_id")).toBe("2344");
  });

  it("shows a title stored after the search as its library row at once", async () => {
    const view = render(SidebarHarness, { props: { client, movies: [stored], totalMovies: 1 } });
    await screen.findByRole("button", { name: "Select The Matrix Reloaded" });
    expect(
      screen.getByRole("button", { name: "Open art for The Matrix Reloaded" }),
    ).toHaveAttribute("data-status", "danger");

    // The first selection stores it; the cached search result still says it is new.
    const reloaded = mediaItem({
      id: 2,
      title: "The Matrix Reloaded",
      media_type: "movie",
      tmdb_id: 604,
      art_status: "complete",
      assets: {
        poster: {
          url: "https://image.tmdb.org/t/p/original/chosen.jpg",
          preview_url: "https://image.tmdb.org/t/p/w342/chosen.jpg",
        },
      },
    });
    await view.rerender({ client, movies: [stored, reloaded], totalMovies: 2 });

    const art = await screen.findByRole("button", { name: "Open art for The Matrix Reloaded" });
    expect(art).toHaveAttribute("data-status", "success");
    expect(
      screen.getByRole("link", { name: "Open poster for The Matrix Reloaded in new tab" }),
    ).toHaveAttribute("href", "https://image.tmdb.org/t/p/original/chosen.jpg");
  });

  it("opens the group's own page from its heading, in a list longer than its window", async () => {
    const many = Array.from({ length: 30 }, (_, index) =>
      collection({
        id: index + 1,
        title: `Saga ${index}`,
        collection_group: index < 25 ? "Weekend" : `Group ${index}`,
      }),
    );
    client.setQueryData(
      listCollectionGroupsOptions().queryKey,
      Array.from({ length: 30 }, (_, index) => ({ name: `Empty ${index}`, set: null })),
    );
    client.setQueryData(listCollectionsOptions().queryKey, many);
    await navigate("/collections");
    render(SidebarHarness, { props: { client } });
    await navigate("/collections", { search: { group: "Weekend" } });
    await fireEvent.click(await screen.findByRole("button", { name: "Configure group Weekend" }));
    await waitFor(() => expect(route.pathname).toBe("/collections/groups/Weekend"));
  });

  it("opens the group of collections Overture does not manage, one of movies and shows", async () => {
    client.setQueryData(listCollectionsOptions().queryKey, [
      collection({
        id: 1,
        title: "Imported",
        managed: false,
        child_count: 3,
        media_types: ["movie", "show"],
      }),
    ]);
    await navigate("/collections");
    render(SidebarHarness, { props: { client } });
    await fireEvent.click(await screen.findByRole("button", { name: "Open group Unmanaged" }));
    expect(await screen.findByText("3 items, movies and shows")).toBeInTheDocument();
  });
});
