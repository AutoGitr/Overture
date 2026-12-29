import { beforeEach, expect, it } from "vitest";
import { DEFAULT_GROUP_POLICY } from "../../../../generated/settings";
import { CollectionGroupEditor } from "../../../../lib/features/collections/collectionGroupEditor.svelte";
import { queryClient } from "../../../../lib/rest/queryClient";
import { notificationState } from "../../../../lib/stores/notificationState.svelte";
import { heldRoute, mockFetchRoutes, type FetchCall } from "../../../helpers/fetch";
import { collectionGenerator } from "../../../helpers/fixtures";
import { settleConfirmation, toastMessages } from "../../../helpers/notifications";
import { construct } from "../../../helpers/render";

function editor() {
  return construct(
    () =>
      new CollectionGroupEditor(
        () => "Films",
        () => [],
      ),
  );
}

beforeEach(() => {
  queryClient.clear();
  notificationState.toasts = [];
});

it("starts over from the saved group when reloaded", async () => {
  mockFetchRoutes({ "/api/collection-groups/Films": { generator: null, minimum_items: 4 } });
  const group = editor();
  group.form.reset({ ...DEFAULT_GROUP_POLICY, minimum_items: 9 });
  await group.reload();
  expect(group.form.current.minimum_items).toBe(4);
});

it("keeps its set when stopping it could not be saved", async () => {
  mockFetchRoutes({
    "/api/collection-groups/Films": ({ init }: FetchCall) =>
      init.method === "PUT"
        ? Response.json({ detail: "Refused" }, { status: 400 })
        : Response.json({ generator: collectionGenerator() }),
  });
  const group = editor();
  await expect.poll(() => group.form.generator).not.toBeNull();
  const stopping = group.stopSet();
  await settleConfirmation(["confirm"]);
  await stopping;
  expect(group.form.generator?.dimension).toBe("decade");
  await expect(group.save()).resolves.toBe(false);
  expect(toastMessages()).toEqual(["Refused"]);
});

it("asks what happens to collections it may hold while they are unknown", async () => {
  mockFetchRoutes({});
  const group = editor();
  expect(group.members).toEqual([]);
  expect(group.candidates).toEqual([]);
  const deleting = group.delete();
  const asked = await settleConfirmation(null);
  await deleting;
  expect(asked.choices).toHaveLength(2);
});

it("keeps an empty group when its deletion is cancelled", async () => {
  const { calls } = mockFetchRoutes({ "/api/collections": [] });
  const group = editor();
  await expect.poll(() => queryClient.isFetching()).toBe(0);
  const deleting = group.delete();
  const asked = await settleConfirmation(null);
  await deleting;
  expect(asked.message).toBe("It holds no collections; only its defaults are removed.");
  expect(calls.every((call) => call.init.method === "GET")).toBe(true);
});

it("asks what happens to collections it may hold, and reports a refusal", async () => {
  const deletion = heldRoute();
  const { calls } = mockFetchRoutes({
    "/api/collections": () => Response.json({ detail: "Away" }, { status: 400 }),
    "/api/collection-groups": [{ name: "Films" }, { name: "Weekend" }],
    "/api/collection-groups/Films": async ({ init }: FetchCall) =>
      init.method === "GET" ? Response.json({}) : deletion.route(),
  });
  const group = editor();
  await expect.poll(() => queryClient.isFetching()).toBe(0);
  let deleting = group.delete();
  const asked = await settleConfirmation(null);
  await deleting;
  expect(asked.choices?.map((choice) => choice.label)).toEqual([
    "Move them to Weekend",
    "Orphan them",
    "Remove them from Overture and media server",
  ]);

  deleting = group.delete();
  await settleConfirmation(["0"]);
  await expect.poll(() => group.busy).toBe(true);
  deletion.answer({ detail: "Refused" }, { status: 400 });
  await deleting;
  expect(calls.at(-1)?.init.body).toBe(JSON.stringify({ collections: "move", group: "Weekend" }));
  expect(toastMessages()).toEqual(["Refused"]);
});
