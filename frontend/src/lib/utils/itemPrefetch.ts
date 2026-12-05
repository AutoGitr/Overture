import {
  getArtSourcesOptions,
  getCatalogSourcesOptions,
  getCatalogStatusOptions,
  getItemOptions,
  getSeasonsOptions,
} from "../../generated/rest/@tanstack/svelte-query.gen";
import { queryClient } from "../rest/queryClient";
import type { ArtSubTab } from "../router/routes";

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
    if (queryClient.getQueryData(getCatalogStatusOptions().queryKey)?.enabled)
      fetches.push(queryClient.query(getCatalogSourcesOptions({ path })));
  } else {
    fetches.push(
      queryClient.query(
        getArtSourcesOptions({ path: { ...path, art_type: landing }, query: { season_id: null } }),
      ),
    );
  }
  for (const fetch of fetches) fetch.catch(() => {});
}
