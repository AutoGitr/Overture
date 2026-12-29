import { expect, it } from "vitest";
import type { CollectionCopyRead } from "../../../../generated/rest/types.gen";
import { serverStandings } from "../../../../lib/utils/collections/copyStandings";

const copy = (overrides: Partial<CollectionCopyRead>): CollectionCopyRead => ({
  server_id: 1,
  server_item_id: "a",
  library_ids: [],
  state: "synced",
  reason: null,
  ...overrides,
});

it("names each server once, with every reason its copies give, and behind before unconfirmed", () => {
  expect(
    serverStandings([
      copy({ state: "unconfirmed", reason: "Not confirmed" }),
      copy({ state: "behind", reason: "Changed" }),
      copy({ state: "behind", reason: "Changed" }),
      copy({ server_id: 2 }),
      copy({ server_id: 3, state: "unconfirmed" }),
    ]),
  ).toEqual([
    { serverId: 1, behind: true, reason: "Not confirmed. Changed" },
    { serverId: 3, behind: false, reason: "" },
  ]);
});
