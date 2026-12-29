import { describe, expect, it } from "vitest";

import {
  type LinkedRecord,
  buildImdbUrl,
  buildMediuxUrl,
  buildPosterDbUrl,
  buildTmdbUrl,
  buildTvdbUrl,
} from "../../../lib/utils/externalLinks";
import { mediaItem } from "../../helpers/fixtures";

const item = mediaItem({ id: 1, title: "Show", media_type: "show", tmdb_id: 117_648 });

describe("buildTmdbUrl", () => {
  it.each([
    ["poster", "posters"],
    ["background", "backdrops"],
  ] as const)("opens collection %s artwork directly", (artType, section) => {
    const collection: LinkedRecord = {
      title: "Saga",
      year: null,
      media_type: "collection",
      tmdb_id: 10,
      tvdb_id: null,
      imdb_id: null,
    };
    expect(buildTmdbUrl(collection, artType)).toBe(
      `https://www.themoviedb.org/collection/10/images/${section}`,
    );
    expect(buildTmdbUrl(collection, "theme")).toBe("https://www.themoviedb.org/collection/10");
  });

  it("keeps the season grid on the item page until drill-down", () => {
    expect(buildTmdbUrl(item, "seasons")).toBe("https://www.themoviedb.org/tv/117648");
  });

  it("uses season-specific links after drill-down", () => {
    expect(buildTmdbUrl(item, "season:2")).toBe(
      "https://www.themoviedb.org/tv/117648/season/2/images/posters",
    );
  });
});

describe("site links", () => {
  const movie = mediaItem({
    id: 2,
    title: "The Matrix",
    media_type: "movie",
    tmdb_id: 603,
    tvdb_id: 169,
  });

  it("names movies and shows the way each site does", () => {
    expect(buildTvdbUrl(movie)).toBe("https://thetvdb.com/dereferrer/movie/169");
    expect(buildTvdbUrl({ ...item, title: "MasterClass: Annie Leibovitz", tvdb_id: 343_797 })).toBe(
      "https://thetvdb.com/dereferrer/series/343797",
    );
    expect(buildPosterDbUrl(item)).toBe("https://theposterdb.com/search?term=Show&section=shows");
    expect(buildMediuxUrl(movie)).toBe("https://mediux.io/movies/603");
    expect(buildMediuxUrl(item)).toBe("https://mediux.io/shows/117648");
    expect(buildMediuxUrl({ ...item, media_type: "collection", tmdb_id: 10 })).toBe(
      "https://mediux.io/collections/10",
    );
    expect(buildImdbUrl("tt0133093")).toBe("https://www.imdb.com/title/tt0133093/");
  });

  it("links to Mediux by the title's TMDB ID alone", () => {
    expect(buildMediuxUrl(null)).toBeNull();
    expect(buildMediuxUrl({ ...item, tmdb_id: null })).toBeNull();
  });

  it("searches for nothing without a title", () => {
    expect(buildPosterDbUrl(null)).toBeNull();
    expect(buildPosterDbUrl({ ...item, title: "" })).toBeNull();
  });
});
