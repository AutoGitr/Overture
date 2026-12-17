import { fireEvent, screen, waitFor } from "@testing-library/svelte";
import { beforeEach, describe, expect, it } from "vitest";
import DetailPanel from "../../../../lib/components/detail/DetailPanel.svelte";
import { queryClient } from "../../../../lib/rest/queryClient";
import { navigate, route } from "../../../../lib/router/routes";
import { settingsState } from "../../../../lib/stores/settingsState.svelte";
import { appSettings, mediaItem, mediaSummary, season } from "../../../helpers/fixtures";
import { mockFetchRoutes, mockOutage } from "../../../helpers/fetch";
import { renderWithQueryClient, retryEach } from "../../../helpers/render";

/**
 * The detail view as it is composed: the header's paste and upload buttons
 * come before the art panel, so they update first when the view changes.
 */
describe("DetailPanel seasons", () => {
  const show = mediaItem({ id: 7, media_type: "show", title: "Firefly" });

  beforeEach(async () => {
    queryClient.clear();
    settingsState.load(appSettings({ auto_match_art: false }));
    mockFetchRoutes({
      "/api/library/items/7/seasons": [1, 2].map((num) =>
        season({ id: num, media_item_id: 7, season_num: num, title: `Season ${num}` }),
      ),
      "/api/library/items/7/art/season_poster/sources": { current_url: null, sources: {} },
    });
    await navigate("/shows", { replace: true });
  });

  it("offers the header's buttons for the season shown, and none once it is left", async () => {
    const { rerender } = renderWithQueryClient(DetailPanel, {
      item: show,
      view: { mode: "art", artSubTab: "seasons", drillSeasonNum: 1 },
    });
    expect(
      await screen.findByRole("button", { name: "Paste URL & save as season poster" }),
    ).toBeInTheDocument();

    await rerender({
      item: show,
      view: { mode: "art", artSubTab: "seasons", drillSeasonNum: null },
    });

    await waitFor(() => expect(screen.queryByRole("button", { name: /Paste URL/ })).toBeNull());
    expect(screen.queryByRole("button", { name: /Upload image/ })).toBeNull();
  });

  it("goes from season to season, and back to all of them", async () => {
    const view = { mode: "art", artSubTab: "seasons", drillSeasonNum: 1 as number } as const;
    const { rerender } = renderWithQueryClient(DetailPanel, { item: show, view });
    expect(await screen.findByText("Season 1")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Prev" })).toBeDisabled();
    await fireEvent.click(screen.getByRole("button", { name: "Next" }));
    await expect.poll(() => route.pathname).toBe("/shows/7-firefly/art/seasons/2");

    await rerender({ item: show, view: { ...view, drillSeasonNum: 2 } });
    expect(screen.getByRole("button", { name: "Next" })).toBeDisabled();
    await fireEvent.click(screen.getByRole("button", { name: "Prev" }));
    await expect.poll(() => route.pathname).toBe("/shows/7-firefly/art/seasons/1");

    await fireEvent.click(screen.getByRole("button", { name: "Firefly" }));
    await expect.poll(() => route.pathname).toBe("/shows/7-firefly/art/seasons");
  });

  it("leaves the season of a TMDB title for all of them", async () => {
    mockFetchRoutes({
      "/api/tmdb/show/1437/art/season_poster/sources": { current_url: null, sources: {} },
    });
    renderWithQueryClient(DetailPanel, {
      preview: {
        media_type: "show",
        tmdb_id: 1437,
        title: "Firefly",
        year: 2002,
        tvdb_id: null,
        imdb_id: null,
        poster_url: null,
        poster_preview_url: null,
        background_url: null,
        existing_item_id: null,
        seasons: [{ season_num: 1, title: "Season 1", poster_url: null, poster_preview_url: null }],
      },
      view: { mode: "art", artSubTab: "seasons", drillSeasonNum: 1 },
    });
    await fireEvent.click(await screen.findByRole("button", { name: "Firefly" }));
    await expect.poll(() => route.pathname).toBe("/shows/tmdb-1437-firefly/art/seasons");
  });

  it("returns to the seasons when the show has none of that number", async () => {
    renderWithQueryClient(DetailPanel, {
      item: show,
      view: { mode: "art", artSubTab: "seasons", drillSeasonNum: 9 },
    });
    await expect.poll(() => route.pathname).toBe("/shows/7-firefly/art/seasons");
  });

  it("shows no art panel until the title itself has loaded", () => {
    renderWithQueryClient(DetailPanel, { summary: mediaSummary({ id: 7, title: "Firefly" }) });
    expect(screen.getByRole("heading", { name: "Firefly" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Paste URL/ })).toBeNull();
  });

  it("offers to read the seasons again", async () => {
    const outage = mockOutage({
      "/api/library/items/7/seasons": [season({ id: 1, media_item_id: 7, season_num: 1 })],
      "/api/library/items/7/art/season_poster/sources": { current_url: null, sources: {} },
    });
    renderWithQueryClient(DetailPanel, {
      item: show,
      view: { mode: "art", artSubTab: "seasons", drillSeasonNum: 1 },
    });
    await screen.findByRole("button", { name: "Retry season" });
    outage.restore();
    await retryEach("season");
    expect(await screen.findByRole("button", { name: "Firefly" })).toBeInTheDocument();
  });
});
