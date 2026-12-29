import {
  getArtSourcesOptions,
  getItemOptions,
  getSeasonsOptions,
} from "../../generated/rest/@tanstack/svelte-query.gen";
import type { ArtType } from "../../generated/rest/types.gen";
import { queryClient } from "../rest/queryClient";
import type { Slot } from "../utils/artTypes";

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

/**
 * Fetch what an item's page shows when it opens on *slot*: its details and
 * that slot's candidates, the slowest of its requests. The page reports a
 * failure itself, so the prefetch drops it.
 */
export function prefetchItemPage(itemId: number, slot: Slot): void {
  const path = { item_id: itemId };
  const fetches: Promise<unknown>[] = [queryClient.query(getItemOptions({ path }))];
  if (slot === "seasons") {
    fetches.push(queryClient.query(getSeasonsOptions({ path })));
  } else if (slot === "poster" || slot === "background") {
    fetches.push(queryClient.query(artSourcesOptions(itemId, slot, null)));
  }
  for (const fetch of fetches) fetch.catch(() => {});
}
