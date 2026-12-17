import { expect, it } from "vitest";
import { askRemoval, removedMessage } from "../../../lib/features/assetRemoval";
import { mockFetchRoutes } from "../../helpers/fetch";
import { settleConfirmation } from "../../helpers/notifications";

it("ticks nothing to start with when there is no selection to forget", async () => {
  mockFetchRoutes({
    "/api/art/removal-options": {
      forget: { count: 0, unavailable: "Nothing is chosen" },
      delete_file: { count: 1, unavailable: null },
      delete_from_server: { count: 1, unavailable: null },
    },
  });
  const asking = askRemoval({ asset: "poster", item_ids: [1] }, "the poster");
  expect((await settleConfirmation(["delete_file"])).initial).toEqual([]);
  await expect(asking).resolves.toEqual({
    forget: false,
    delete_file: true,
    delete_from_server: false,
  });
});

it("counts the files of several targets", () => {
  expect(
    removedMessage(
      "the posters",
      { forget: false, delete_file: true, delete_from_server: false },
      true,
    ),
  ).toBe("Removed the posters: deleted the local files.");
});
