import { afterEach, describe, expect, it, vi } from "vitest";
import {
  getArtSourcesOptions,
  getItemOptions,
  getSeasonsOptions,
} from "../../../generated/rest/@tanstack/svelte-query.gen";
import { queryClient } from "../../../lib/rest/queryClient";
import { prefetchItemPage } from "../../../lib/features/itemPrefetch";

const path = { item_id: 7 };

function fetchedKeys(): unknown[] {
  return vi.mocked(queryClient.query).mock.calls.map(([options]) => options.queryKey);
}

describe("prefetchItemPage", () => {
  afterEach(() => {
    queryClient.clear();
  });

  it("fetches the item and what the tab it opens on reads", () => {
    vi.spyOn(queryClient, "query").mockResolvedValue(null);

    prefetchItemPage(7, "background");
    prefetchItemPage(7, "seasons");
    prefetchItemPage(7, "theme");

    expect(fetchedKeys()).toEqual([
      getItemOptions({ path }).queryKey,
      getArtSourcesOptions({
        path: { ...path, art_type: "background" },
        query: { season_id: null, media_servers: false },
      }).queryKey,
      getItemOptions({ path }).queryKey,
      getSeasonsOptions({ path }).queryKey,
      getItemOptions({ path }).queryKey,
    ]);
  });

  it("leaves a failure to the page", async () => {
    const query = vi.spyOn(queryClient, "query").mockRejectedValue(new Error("offline"));

    // A rejection nobody handles fails the test.
    prefetchItemPage(7, "theme");

    await expect(query.mock.results[0]?.value).rejects.toThrow("offline");
  });
});
