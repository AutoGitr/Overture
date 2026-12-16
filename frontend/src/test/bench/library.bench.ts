// What the interface does with a whole library each time it changes, at the
// size the backend benchmarks list. Run by hand with the backend's:
// `uv run python -m scripts.benchmarks`.
import { test } from "vitest";
import { listItemsOptions } from "../../generated/rest/@tanstack/svelte-query.gen";
import type { MediaItemListResponse } from "../../generated/rest/types.gen";
import { upsertLibraryItem } from "../../lib/rest/cache";
import { queryClient } from "../../lib/rest/queryClient";
import { formatInstant } from "../../lib/utils/popupFormat";
import { sortBy } from "../../lib/utils/sidebar/sidebarSorts";
import { mediaItem, mediaSummary } from "../helpers/fixtures";

const TITLES = 10_000;

const summaries = Array.from({ length: TITLES }, (_, index) =>
  mediaSummary({
    id: index + 1,
    title: `Title ${(index * 7919) % TITLES}`,
    year: 1950 + (index % 75),
    server_added_at: new Date(Date.UTC(2020, 0, 1) + index * 3_600_000).toISOString(),
  }),
);
const response: MediaItemListResponse = { items: summaries, total: TITLES };
const body = JSON.stringify(response);
const listKey = listItemsOptions({ query: { media_type: "movie" } }).queryKey;

test("parse the library response", async ({ bench }) => {
  await bench("parse", () => JSON.parse(body) as unknown).run();
});

test("sort the library", async ({ bench }) => {
  await bench.compare(
    bench("by title", () => sortBy([...summaries], "library", "title", "asc")),
    bench("by date added", () => sortBy([...summaries], "library", "server_added_at", "desc")),
  );
});

test("apply one realtime item update", async ({ bench }) => {
  await bench(
    "upsert",
    {
      beforeEach: () => {
        queryClient.setQueryData(listKey, response);
      },
    },
    () => {
      upsertLibraryItem(mediaItem({ id: TITLES / 2, title: "Renamed" }));
    },
  ).run();
});

test("format every added time", async ({ bench }) => {
  await bench("format", () => {
    let length = 0;
    for (const summary of summaries) {
      if (summary.server_added_at) length += formatInstant(summary.server_added_at).length;
    }
    return length;
  }).run();
});
