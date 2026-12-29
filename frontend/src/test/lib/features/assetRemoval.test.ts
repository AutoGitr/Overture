import { beforeEach, expect, it } from "vitest";
import type { RemovalTarget } from "../../../generated/rest/types.gen";
import { AssetRemover } from "../../../lib/features/assetRemoval";
import { notificationState } from "../../../lib/stores/notificationState.svelte";
import { mockFetchRoutes } from "../../helpers/fetch";
import { settleConfirmation, toastMessages } from "../../helpers/notifications";
import { construct } from "../../helpers/render";

const records = [
  { id: 1, title: "Alien" },
  { id: 2, title: "Heat" },
];
const posters = (count: number) => `the poster of ${count}`;

beforeEach(() => {
  notificationState.toasts = [];
});

/** Remove *target*'s posters, *chosen* in the dialog; what was asked and sent. */
async function remove(target: RemovalTarget, chosen: string[], result: object, forgettable = 1) {
  const { calls } = mockFetchRoutes({
    "/api/assets/removal-options": {
      forget: { count: forgettable, unavailable: forgettable ? null : "Nothing is chosen" },
      delete_file: { count: 1, unavailable: null },
      delete_from_server: { count: 1, unavailable: null },
    },
    "/api/assets/removal": result,
  });
  const removing = construct(() => new AssetRemover()).remove(
    records.filter(({ id }) => target.item_ids?.includes(id)),
    target,
    posters,
  );
  const asked = await settleConfirmation(chosen);
  await removing;
  return { asked, sent: JSON.parse(String(calls[1]?.init.body)) as unknown };
}

it("sends only what was chosen, and ticks nothing without a selection to forget", async () => {
  const target = { asset: "poster", item_ids: [1] } as const;
  const { asked, sent } = await remove(
    { ...target, item_ids: [1] },
    ["delete_file"],
    { ids: [1], errors: {} },
    0,
  );
  expect(asked.initial).toEqual([]);
  expect(sent).toEqual({
    target,
    removal: { forget: false, delete_file: true, delete_from_server: false },
  });
  expect(toastMessages()).toEqual(["Removed the poster of 1: deleted the local file."]);
});

it("says why one record's asset stays", async () => {
  await remove({ asset: "poster", item_ids: [1] }, ["forget"], {
    ids: [],
    errors: { 1: "Locked" },
  });
  expect(toastMessages()).toEqual(["Locked"]);
});

it("counts what went of several records, and names those it stays with", async () => {
  await remove({ asset: "poster", item_ids: [1, 2] }, ["delete_file"], {
    ids: [2],
    errors: { 1: "Locked" },
  });
  expect(toastMessages()).toEqual([
    "Removed the poster of 1: deleted the local files. 1 failed: Alien: Locked",
  ]);
});
