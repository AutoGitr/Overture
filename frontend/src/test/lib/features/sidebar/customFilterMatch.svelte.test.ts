import { beforeEach, expect, it } from "vitest";
import type { ConditionOutput } from "../../../../generated/rest/types.gen";
import { CustomFilterMatch } from "../../../../lib/features/sidebar/customFilterMatch.svelte";
import { queryClient } from "../../../../lib/rest/queryClient";
import { heldRoute, mockFetchRoutes } from "../../../helpers/fetch";
import { mediaSummary } from "../../../helpers/fixtures";
import { construct } from "../../../helpers/render";

const monitored = { kind: "field", field: "monitored", operator: "is", value: true };
const genre = { kind: "field", field: "genre", operator: "is", value: "Horror" };

function saved(id: number, conditions: unknown[]) {
  return {
    id,
    name: `Filter ${id}`,
    media_type: "movie",
    media_types: ["movie"],
    criteria: { mode: "all", conditions: conditions as ConditionOutput[], groups: [] },
  };
}
const filters = [saved(1, [monitored]), saved(2, [genre]), saved(3, [])];

function match(filterId: number | null) {
  return construct(() => new CustomFilterMatch(() => ({ mediaType: "movie", filterId })));
}

beforeEach(() => queryClient.clear());

it("tests library status against the live list, asking the server nothing", async () => {
  const { calls } = mockFetchRoutes({ "/api/library/filters/saved": filters });
  const filter = match(1);
  await expect.poll(() => filter.predicate).not.toBeNull();
  expect(filter.predicate?.(mediaSummary({ monitored: true }))).toBe(true);
  expect(filter.predicate?.(mediaSummary({ monitored: false }))).toBe(false);
  expect(calls).toHaveLength(1);
});

it("keeps no title until the server has matched the metadata", async () => {
  const matching = heldRoute();
  mockFetchRoutes({
    "/api/library/filters/saved": filters,
    "/api/library/filters/match": matching.route,
  });
  const filter = match(2);
  await expect.poll(() => filter.predicate).not.toBeNull();
  const item = mediaSummary({ id: 4 });
  expect(filter.predicate?.(item)).toBe(false);
  matching.answer({ item_ids: [[4]] });
  await expect.poll(() => filter.predicate?.(item)).toBe(true);
});

it("keeps every title for a filter without conditions or no filter", async () => {
  const { calls } = mockFetchRoutes({ "/api/library/filters/saved": filters });
  const filter = match(3);
  await expect.poll(() => calls.length).toBe(1);
  expect(filter.predicate).toBeNull();
  expect(construct(() => new CustomFilterMatch(() => null)).predicate).toBeNull();
});
