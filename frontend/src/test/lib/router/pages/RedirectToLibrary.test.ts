import { fireEvent } from "@testing-library/svelte";
import { beforeEach, describe, expect, it, vi } from "vitest";
import RedirectToLibrary from "../../../../lib/router/pages/RedirectToLibrary.svelte";
import { navigate, route } from "../../../../lib/router/routes";
import { queryClient } from "../../../../lib/rest/queryClient";
import { mockFetch, mockFetchRoutes, type FetchCall } from "../../../helpers/fetch";
import { appSettings, catalogStatus, mediaServers } from "../../../helpers/fixtures";
import { renderWithQueryClient } from "../../../helpers/render";

describe("RedirectToLibrary", () => {
  beforeEach(async () => {
    queryClient.clear();
    await navigate("/collections");
  });

  it.each([
    { movies: true, shows: true, expected: "/movies" },
    { movies: true, shows: false, expected: "/movies" },
    { movies: false, shows: true, expected: "/shows" },
    { movies: false, shows: false, expected: "/movies" },
  ])(
    "selects $expected with movies=$movies and shows=$shows",
    async ({ movies, shows, expected }) => {
      mockFetchRoutes({
        "/api/settings": appSettings({ media_servers: mediaServers("plex") }),
        "/api/catalog/status": catalogStatus(),
        "/api/library/libraries": ({ url }: FetchCall) =>
          Response.json(
            (url.includes("media_type=movie") ? movies : shows)
              ? [{ id: "1", title: "Library", media_type: "movie", server_id: 1, count: 1 }]
              : [],
          ),
      });
      const pushState = vi.spyOn(history, "pushState");

      renderWithQueryClient(RedirectToLibrary);

      await vi.waitFor(() => expect(route.pathname).toBe(expected));
      expect(pushState).not.toHaveBeenCalled();
    },
  );

  it.each([
    { enabled: true, browse: true, expected: "/overturedb/movies" },
    { enabled: true, browse: false, expected: "/movies" },
    { enabled: false, browse: true, expected: "/movies" },
  ])(
    "opens $expected without a media server when OvertureDB is enabled=$enabled and browsable=$browse",
    async ({ enabled, browse, expected }) => {
      mockFetchRoutes({
        "/api/settings": appSettings({ media_servers: [], overturedb_browse: browse }),
        "/api/catalog/status": catalogStatus({ enabled }),
        "/api/library/libraries": [],
      });

      renderWithQueryClient(RedirectToLibrary);

      await vi.waitFor(() => expect(route.pathname).toBe(expected));
    },
  );

  it("keeps the route on failure and offers a retry", async () => {
    mockFetch({ detail: "Unavailable" }, { status: 400 });
    const view = renderWithQueryClient(RedirectToLibrary);
    await view.findByRole("alert");
    expect(route.pathname).toBe("/collections");
    mockFetchRoutes({
      "/api/settings": appSettings(),
      "/api/library/libraries": [],
    });
    await fireEvent.click(view.getByRole("button", { name: "Retry libraries" }));
    await vi.waitFor(() => expect(route.pathname).toBe("/movies"));
  });

  it("waits for the catalog's status when there is no media server", async () => {
    const { promise: status, resolve: answer } = Promise.withResolvers<Response>();
    const { calls } = mockFetchRoutes({
      "/api/settings": appSettings({ media_servers: [] }),
      "/api/catalog/status": async () => status,
      "/api/library/libraries": [],
    });
    renderWithQueryClient(RedirectToLibrary);
    await vi.waitFor(() => expect(calls).toHaveLength(4));
    expect(route.pathname).toBe("/collections");

    answer(Response.json(catalogStatus()));

    await vi.waitFor(() => expect(route.pathname).toBe("/overturedb/movies"));
  });

  it.each(["movie", "show"])("stays put while the %s libraries are unread", async (missing) => {
    mockFetchRoutes({
      "/api/settings": appSettings({ media_servers: mediaServers("plex") }),
      "/api/catalog/status": catalogStatus(),
      "/api/library/libraries": ({ url }: FetchCall) =>
        url.includes(`media_type=${missing}`)
          ? Response.json({ detail: "Unavailable" }, { status: 400 })
          : Response.json([]),
    });
    const view = renderWithQueryClient(RedirectToLibrary);

    expect(await view.findByRole("alert")).toHaveTextContent("Data is unavailable.");
    expect(route.pathname).toBe("/collections");
  });
});
