import {
  getArtSourcesOptions,
  getCatalogSourcesOptions,
  getCatalogStatusOptions,
  getItemOptions,
  getSeasonsOptions,
} from "../../generated/rest/@tanstack/svelte-query.gen";
import type { ArtType } from "../../generated/rest/types.gen";
import { queryClient } from "../rest/queryClient";
import type { ArtSubTab } from "../router/routes";

/**
 * The query for a slot's art candidates, as the art tab reads and a prefetch
 * warms it; *mediaServers* asks the servers the settings leave out.
 */
export function artSourcesOptions(
  itemId: number,
  artType: ArtType,
  seasonId: number | null,
  mediaServers = false,
) {
  return getArtSourcesOptions({
    path: { item_id: itemId, art_type: artType },
    query: { season_id: seasonId, media_servers: mediaServers },
  });
}

/** The tab an item's page opens on. */
export type ItemLanding = ArtSubTab | "themes";

/**
 * Fetch what an item's page shows when it opens on *landing*: its details and
 * that tab's candidates, the slowest of its requests. The page reports a
 * failure itself, so the prefetch drops it.
 */
export function prefetchItemPage(itemId: number, landing: ItemLanding): void {
  const path = { item_id: itemId };
  const fetches: Promise<unknown>[] = [queryClient.query(getItemOptions({ path }))];
  if (landing === "seasons") {
    fetches.push(queryClient.query(getSeasonsOptions({ path })));
  } else if (landing === "themes") {
    // The theme tab reads OvertureDB's candidates only while it is enabled.
    if (queryClient.getQueryData(getCatalogStatusOptions().queryKey)?.enabled) {
      fetches.push(queryClient.query(getCatalogSourcesOptions({ path })));
    }
  } else {
    fetches.push(queryClient.query(artSourcesOptions(itemId, landing, null)));
  }
  for (const fetch of fetches) fetch.catch(() => {});
}
