import { createTitleSeasons } from "../../../../lib/rest/queries";
import { seasonView } from "../../../../lib/router/routes";
import { fireEvent } from "@testing-library/svelte";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { getSeasonsOptions } from "../../../../generated/rest/@tanstack/svelte-query.gen";
import { client } from "../../../../generated/rest/client.gen";
import SeasonGrid from "../../../../lib/components/detail/SeasonGrid.svelte";
import { invalidateSeasons } from "../../../../lib/rest/cache";
import { queryClient } from "../../../../lib/rest/queryClient";
import { mockFetchSequence, mockOutage } from "../../../helpers/fetch";
import { season as fixtureSeason, mediaItem } from "../../../helpers/fixtures";
import { renderWithQueryClient, retryEach, construct } from "../../../helpers/render";

const show = mediaItem({ id: 7, title: "Twin Peaks", media_type: "show" });
const movie = mediaItem({ id: 8, title: "Alien", media_type: "movie" });

function seasons(title: string) {
  return [fixtureSeason({ id: 70, media_item_id: 7, season_num: 1, title, episode_count: 3 })];
}

describe("SeasonGrid query lifecycle", () => {
  const onview = vi.fn();

  beforeEach(() => {
    onview.mockReset();
    queryClient.clear();
    client.setConfig({ baseUrl: location.origin });
  });

  it("renders seasons for the selected show", async () => {
    mockFetchSequence([{ body: seasons("Season 1") }]);

    const view = renderWithQueryClient(SeasonGrid, { onview, item: show, preview: null });

    expect(await view.findByText("Season 1")).toBeInTheDocument();
    expect(view.getByText("3 episodes")).toBeInTheDocument();
  });

  it("refreshes rendered seasons after invalidation", async () => {
    mockFetchSequence([{ body: seasons("Season 1") }, { body: seasons("Season One") }]);

    const view = renderWithQueryClient(SeasonGrid, { onview, item: show, preview: null });
    await view.findByText("Season 1");

    await invalidateSeasons(show.id);

    expect(await view.findByText("Season One")).toBeInTheDocument();
  });

  it("shows a TMDB title's seasons without asking the server", async () => {
    const { calls } = mockFetchSequence([]);
    const preview = {
      media_type: "show" as const,
      tmdb_id: 1399,
      title: "Show",
      year: null,
      tvdb_id: null,
      imdb_id: null,
      poster_url: null,
      poster_preview_url: null,
      background_url: null,
      existing_item_id: null,
      seasons: [
        {
          season_num: 0,
          title: "Specials",
          poster_url: null,
          poster_preview_url: "https://image.tmdb.org/t/p/w342/specials.jpg",
        },
      ],
    };

    const view = renderWithQueryClient(SeasonGrid, { onview, item: null, preview });

    expect(await view.findByText("Specials")).toBeInTheDocument();
    expect(calls).toEqual([]);
    await fireEvent.click(view.getByRole("button", { name: /Specials/ }));
    expect(onview).toHaveBeenCalledWith(seasonView(0));
  });

  it("asks for nothing when the selection is a movie", () => {
    const { calls } = mockFetchSequence([]);

    renderWithQueryClient(SeasonGrid, { onview, item: movie, preview: null });

    expect(calls).toEqual([]);
    expect(
      queryClient.getQueryData(getSeasonsOptions({ path: { item_id: movie.id } }).queryKey),
    ).toBeUndefined();
  });

  it("reads the seasons again after a failure, and opens one's art", async () => {
    const outage = mockOutage({ "/api/library/items/7/seasons": seasons("Season 1") });
    const view = renderWithQueryClient(SeasonGrid, { onview, item: show, preview: null });
    await view.findByRole("button", { name: "Retry seasons" });
    outage.restore();
    await retryEach("seasons");

    await fireEvent.click(await view.findByRole("button", { name: /Season 1/ }));
    expect(onview).toHaveBeenCalledWith(seasonView(1));
  });

  it("opens a catalog entry's season there", async () => {
    mockFetchSequence([]);
    const view = renderWithQueryClient(SeasonGrid, {
      onview,
      item: show,
      preview: null,
      catalog: {
        target: { media_type: "show", entry_key: "twin-peaks" },
        seasons: [{ season_num: 1, title: null, poster_url: null, poster_preview_url: null }],
      } as never,
    });
    await fireEvent.click(await view.findByRole("button", { name: /Season 1/ }));
    expect(onview).toHaveBeenCalledWith(seasonView(1));
  });

  it("says when a show has no seasons", async () => {
    mockFetchSequence([{ body: [] }]);
    const view = renderWithQueryClient(SeasonGrid, { onview, item: show, preview: null });
    expect(await view.findByText("No seasons found")).toBeInTheDocument();
  });
});

it("has no seasons of neither a title nor a preview", () => {
  expect(
    construct(() => createTitleSeasons(() => ({ item: null, preview: null })).seasons),
  ).toEqual([]);
});
