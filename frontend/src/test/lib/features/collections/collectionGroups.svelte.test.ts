import { beforeEach, describe, expect, it } from "vitest";
import type { CollectionRead } from "../../../../generated/rest/types.gen";
import {
  choosableCollections,
  CollectionGroupActions,
  groupOptions,
} from "../../../../lib/features/collections/collectionGroups.svelte";
import { queryClient } from "../../../../lib/rest/queryClient";
import { notificationState } from "../../../../lib/stores/notificationState.svelte";
import { heldRoute, mockFetchRoutes } from "../../../helpers/fetch";
import { collection } from "../../../helpers/fixtures";
import { settleConfirmation, toastMessages } from "../../../helpers/notifications";
import { construct } from "../../../helpers/render";

function actionsFor(members: CollectionRead[] | null) {
  return construct(
    () =>
      new CollectionGroupActions(
        () => "Films",
        () => ["Weekend"],
        () => members,
      ),
  );
}

beforeEach(() => {
  queryClient.clear();
  notificationState.toasts = [];
});

it("lists each group once by name, with the one held", () => {
  expect(groupOptions(["Weekend", "Films"], "Films").map((option) => option.value)).toEqual([
    "Films",
    "Weekend",
  ]);
});

describe("a group's actions", () => {
  it("renames only to a name, and one change at a time", async () => {
    const change = heldRoute();
    const { calls } = mockFetchRoutes({ "/api/collection-groups/Films": change.route });
    const actions = actionsFor([]);
    actions.name = "  ";
    await expect(actions.rename()).resolves.toBeNull();
    actions.name = " Cinema ";
    const renaming = actions.rename();
    await expect.poll(() => actions.busy).toBe(true);
    await expect(actions.rename()).resolves.toBeNull();
    await expect(actions.delete()).resolves.toBe(false);
    change.answer({});
    await expect(renaming).resolves.toBe("Cinema");
    expect(calls).toHaveLength(1);
  });

  it("keeps an empty group when its deletion is cancelled", async () => {
    const { calls } = mockFetchRoutes({});
    const deleting = actionsFor([]).delete();
    const asked = await settleConfirmation(null);
    await expect(deleting).resolves.toBe(false);
    expect(asked.message).toBe("It holds no collections; only its defaults are removed.");
    expect(calls).toEqual([]);
  });

  it("asks what happens to collections it may hold, and reports a refusal", async () => {
    const deletion = heldRoute();
    const { calls } = mockFetchRoutes({ "/api/collection-groups/Films": deletion.route });
    const actions = actionsFor(null);
    let deleting = actions.delete();
    const asked = await settleConfirmation(null);
    await expect(deleting).resolves.toBe(false);
    expect(asked.choices?.map((choice) => choice.label)).toEqual([
      "Move them to Weekend",
      "Orphan them",
      "Remove them from Overture and media server",
    ]);

    deleting = actions.delete();
    await settleConfirmation(["0"]);
    await expect.poll(() => actions.deleting).toBe(true);
    deletion.answer({ detail: "Refused" }, { status: 400 });
    await expect(deleting).resolves.toBe(false);
    expect(calls[0]?.init.body).toBe(JSON.stringify({ collections: "move", group: "Weekend" }));
    expect(toastMessages()).toEqual(["Refused"]);
  });
});

it("offers the collections Overture manages, not separators or unmanaged ones", async () => {
  mockFetchRoutes({
    "/api/collections": [
      collection({ id: 1, title: "Saga" }),
      collection({ id: 2, title: "Alien" }),
      collection({ id: 3, title: "Films", kind: "separator" }),
      collection({ id: 4, title: "Plex's", managed: false, collection_group: null }),
    ],
  });
  const choosable = construct(() => choosableCollections(() => true));
  await expect.poll(() => choosable().map((row) => row.title)).toEqual(["Alien", "Saga"]);
});
