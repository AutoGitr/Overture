import { beforeEach, expect, it } from "vitest";
import { CatalogDraft } from "../../../lib/features/catalogDraft";
import { queryClient } from "../../../lib/rest/queryClient";
import { notificationState } from "../../../lib/stores/notificationState.svelte";
import { heldRoute, mockFetchRoutes } from "../../helpers/fetch";
import { catalogDetail } from "../../helpers/fixtures";
import { toastMessages } from "../../helpers/notifications";
import { construct } from "../../helpers/render";

const target = { media_type: "movie", entry_key: "tmdb-348" } as const;

beforeEach(() => {
  queryClient.clear();
  notificationState.toasts = [];
});

it("changes nothing without an entry", async () => {
  const { calls } = mockFetchRoutes({});
  const draft = construct(() => new CatalogDraft(() => null));
  await expect(draft.save({ no_theme: true })).resolves.toBe(false);
  await draft.discard();
  expect(calls).toEqual([]);
});

it("sends one change at a time", async () => {
  const saving = heldRoute();
  const { calls } = mockFetchRoutes({ "/api/catalog/catalog/movie/tmdb-348/draft": saving.route });
  const draft = construct(() => new CatalogDraft(() => target));
  const saved = draft.save({ no_theme: true });
  await expect.poll(() => draft.busy).toBe(true);
  await expect(draft.save({ no_theme: false })).resolves.toBe(false);
  await draft.discard();
  saving.answer(catalogDetail());
  await expect(saved).resolves.toBe(true);
  expect(calls).toHaveLength(1);
  expect(toastMessages()).toEqual(["Saved to the OvertureDB draft."]);
});
