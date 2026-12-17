import { beforeEach, expect, it } from "vitest";
import { PresetUses } from "../../../../lib/features/collections/presetUses.svelte";
import { queryClient } from "../../../../lib/rest/queryClient";
import { notificationState } from "../../../../lib/stores/notificationState.svelte";
import { mockFetchRoutes } from "../../../helpers/fetch";
import { toastMessages } from "../../../helpers/notifications";
import { construct } from "../../../helpers/render";

const refused = () => Response.json({ detail: "Refused" }, { status: 400 });

beforeEach(() => {
  queryClient.clear();
  notificationState.toasts = [];
});

it("leaves a collection saved when its preset cannot be tracked", async () => {
  mockFetchRoutes({ "/api/collections/presets/uses": refused });
  const uses = construct(() => new PresetUses(false));
  await uses.record({ collection_id: 1, preset_id: "films", item: "Saga" });
  expect(toastMessages()).toEqual(["Refused"]);
});

it("reports changes that could not be reviewed", async () => {
  mockFetchRoutes({ "/api/collections/presets/uses/review": refused });
  const uses = construct(() => new PresetUses(false));
  await expect(uses.review({ group: "Films" }, true)).resolves.toBe(false);
  expect(toastMessages()).toEqual(["Refused"]);
});

it("tracks what a collection was saved from without a word", async () => {
  const { calls } = mockFetchRoutes({ "/api/collections/presets/uses": {} });
  const uses = construct(() => new PresetUses(false));
  await uses.record({ collection_id: 1, preset_id: "films", item: "Saga" });
  expect(calls).toHaveLength(1);
  expect(toastMessages()).toEqual([]);
});
