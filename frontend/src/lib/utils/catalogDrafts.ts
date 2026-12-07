import { listCatalogEntriesOptions } from "../../generated/rest/@tanstack/svelte-query.gen";
import { discardCatalogDrafts } from "../../generated/rest/sdk.gen";
import type { CatalogEntryRow, CatalogMediaType } from "../../generated/rest/types.gen";
import { invalidateTags } from "../rest/cache";
import { queryClient } from "../rest/queryClient";

const CATALOG_MEDIA_TYPES: readonly CatalogMediaType[] = ["movie", "show", "collection"];

/**
 * Discard the drafts of *entries*, by media type; return how many were discarded.
 *
 * Given *exportedAt*, when an export started, only the drafts it carried go.
 */
export async function discardDrafts(
  entries: readonly CatalogEntryRow[],
  exportedAt?: string,
): Promise<number> {
  let discarded = 0;
  try {
    for (const mediaType of CATALOG_MEDIA_TYPES) {
      const keys = entries
        .filter((entry) => entry.media_type === mediaType && entry.has_draft)
        .map((entry) => entry.entry_key);
      if (keys.length === 0) continue;
      const { data } = await discardCatalogDrafts({
        path: { media_type: mediaType },
        body: { entry_keys: keys, exported_at: exportedAt },
        throwOnError: true,
      });
      discarded += data.discarded;
    }
  } finally {
    // A type that failed leaves the ones before it discarded.
    await invalidateTags(["catalog"]);
  }
  return discarded;
}

/** Every catalog entry that holds a draft, across movies, shows and collections. */
export async function draftedEntries(): Promise<CatalogEntryRow[]> {
  const lists = await Promise.all(
    CATALOG_MEDIA_TYPES.map(async (mediaType) =>
      queryClient.query(listCatalogEntriesOptions({ query: { media_type: mediaType } })),
    ),
  );
  return lists.flat().filter((entry) => entry.has_draft);
}
