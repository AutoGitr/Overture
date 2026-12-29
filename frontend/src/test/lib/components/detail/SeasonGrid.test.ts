import { fireEvent } from "@testing-library/svelte";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { getSeasonsOptions } from "../../../../generated/rest/@tanstack/svelte-query.gen";
import { client } from "../../../../generated/rest/client.gen";
import SeasonGrid from "../../../../lib/components/detail/SeasonGrid.svelte";
import { invalidateSeasons } from "../../../../lib/rest/cache";
import { queryClient } from "../../../../lib/rest/queryClient";
import { mockFetchSequence, mockOutage } from "../../../helpers/fetch";
import {
  season as fixtureSeason,
  itemSubject,
  mediaItem,
  tmdbPreview,
} from "../../../helpers/fixtures";
import { renderWithQueryClient, retryEach } from "../../../helpers/render";

const show = mediaItem({ id: 7, title: "Twin Peaks", media_type: "show" });
const movie = mediaItem({ id: 8, title: "Alien", media_type: "movie" });

function seasons(title: string) {
  return [fixtureSeason({ id: 70, media_item_id: 7, season_num: 1, title, episode_count: 3 })];
}

describe("SeasonGrid query lifecycle", () => {
  const onopen = vi.fn();

  beforeEach(() => {
    onopen.mockReset();
    queryClient.clear();
    client.setConfig({ baseUrl: location.origin });
  });

  it("renders seasons for the selected show", async () => {
    mockFetchSequence([{ body: seasons("Season 1") }]);

    const view = renderWithQueryClient(SeasonGrid, { subject: itemSubject(show), onopen });

    expect(await view.findByText("Season 1")).toBeInTheDocument();
    expect(view.getByText("3 episodes")).toBeInTheDocument();
  });

  it("refreshes rendered seasons after invalidation", async () => {
    mockFetchSequence([{ body: seasons("Season 1") }, { body: seasons("Season One") }]);

    const view = renderWithQueryClient(SeasonGrid, { subject: itemSubject(show), onopen });
    await view.findByText("Season 1");

    await invalidateSeasons(show.id);

    expect(await view.findByText("Season One")).toBeInTheDocument();
  });

  it("shows a TMDB title's seasons without asking the server", async () => {
    const { calls } = mockFetchSequence([]);
    const preview = tmdbPreview({
      media_type: "show" as const,
      tmdb_id: 1399,
      title: "Show",
      year: null,
      seasons: [
        {
          season_num: 0,
          title: "Specials",
          poster_url: null,
          poster_preview_url: "https://image.tmdb.org/t/p/w342/specials.jpg",
        },
      ],
    });

    const view = renderWithQueryClient(SeasonGrid, {
      subject: { kind: "tmdb", preview },
      onopen,
    });

    expect(await view.findByText("Specials")).toBeInTheDocument();
    expect(calls).toEqual([]);
    await fireEvent.click(view.getByRole("button", { name: /Specials/ }));
    expect(onopen).toHaveBeenCalledWith("season:0");
  });

  it("asks for nothing when the selection is a movie", () => {
    const { calls } = mockFetchSequence([]);

    renderWithQueryClient(SeasonGrid, { subject: itemSubject(movie), onopen });

    expect(calls).toEqual([]);
    expect(
      queryClient.getQueryData(getSeasonsOptions({ path: { item_id: movie.id } }).queryKey),
    ).toBeUndefined();
  });

  it("reads the seasons again after a failure, and opens one's art", async () => {
    const outage = mockOutage({ "/api/library/items/7/seasons": seasons("Season 1") });
    const view = renderWithQueryClient(SeasonGrid, { subject: itemSubject(show), onopen });
    await view.findByRole("button", { name: "Retry seasons" });
    outage.restore();
    await retryEach("seasons");

    await fireEvent.click(await view.findByRole("button", { name: /Season 1/ }));
    expect(onopen).toHaveBeenCalledWith("season:1");
  });

  it("opens a catalog entry's season there", async () => {
    mockFetchSequence([]);
    const view = renderWithQueryClient(SeasonGrid, {
      subject: {
        kind: "catalog",
        catalog: {
          target: { media_type: "show", entry_key: "twin-peaks" },
          seasons: [{ season_num: 1, title: null, poster_url: null, poster_preview_url: null }],
        } as never,
      },
      onopen,
    });
    await fireEvent.click(await view.findByRole("button", { name: /Season 1/ }));
    expect(onopen).toHaveBeenCalledWith("season:1");
  });

  it("says nothing of the seasons while the show itself is loading", () => {
    mockFetchSequence([]);
    const view = renderWithQueryClient(SeasonGrid, {
      onopen,
      subject: { kind: "item", shown: show, item: null },
    });
    expect(view.queryByText("No seasons found")).toBeNull();
  });

  it("says when a show has no seasons", async () => {
    mockFetchSequence([{ body: [] }]);
    const view = renderWithQueryClient(SeasonGrid, { subject: itemSubject(show), onopen });
    expect(await view.findByText("No seasons found")).toBeInTheDocument();
  });
});
