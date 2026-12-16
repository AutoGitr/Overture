import { afterEach, describe, expect, it, vi } from "vitest";
import {
  getArtSourcesOptions,
  getCatalogSourcesOptions,
  getCatalogStatusOptions,
  getItemOptions,
  getSeasonsOptions,
} from "../../../generated/rest/@tanstack/svelte-query.gen";
import { queryClient } from "../../../lib/rest/queryClient";
import { prefetchItemPage } from "../../../lib/features/itemPrefetch";
import { realtimeSnapshot } from "../../helpers/fixtures";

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

    expect(fetchedKeys()).toEqual([
      getItemOptions({ path }).queryKey,
      getArtSourcesOptions({
        path: { ...path, art_type: "background" },
        query: { season_id: null, media_servers: false },
      }).queryKey,
      getItemOptions({ path }).queryKey,
      getSeasonsOptions({ path }).queryKey,
    ]);
  });

  it("fetches OvertureDB's theme candidates only while it is enabled", () => {
    vi.spyOn(queryClient, "query").mockRejectedValue(new Error("Offline"));
    const status = realtimeSnapshot().catalog_status;
    queryClient.setQueryData(getCatalogStatusOptions().queryKey, { ...status, enabled: false });
    prefetchItemPage(7, "themes");
    queryClient.setQueryData(getCatalogStatusOptions().queryKey, { ...status, enabled: true });
    prefetchItemPage(7, "themes");

    expect(fetchedKeys()).toEqual([
      getItemOptions({ path }).queryKey,
      getItemOptions({ path }).queryKey,
      getCatalogSourcesOptions({ path }).queryKey,
    ]);
  });
});
