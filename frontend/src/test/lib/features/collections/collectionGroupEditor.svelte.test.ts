import { beforeEach, expect, it } from "vitest";
import { CollectionGroupEditor } from "../../../../lib/features/collections/collectionGroupEditor.svelte";
import { defaultGenerator } from "../../../../lib/features/collections/collectionFormShared.svelte";
import { queryClient } from "../../../../lib/rest/queryClient";
import { notificationState } from "../../../../lib/stores/notificationState.svelte";
import { mockFetchRoutes, type FetchCall } from "../../../helpers/fetch";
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
  group.form.reset({ generator: null, minimum_items: 9 });
  await group.reload();
  expect(group.form.current.minimum_items).toBe(4);
});

it("keeps its set when stopping it could not be saved", async () => {
  mockFetchRoutes({
    "/api/collection-groups/Films": ({ init }: FetchCall) =>
      init.method === "PUT"
        ? Response.json({ detail: "Refused" }, { status: 400 })
        : Response.json({ generator: defaultGenerator() }),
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
