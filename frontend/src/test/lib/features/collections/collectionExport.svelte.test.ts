import { beforeEach, expect, it, vi } from "vitest";
import { CollectionExport } from "../../../../lib/features/collections/collectionExport.svelte";
import { queryClient } from "../../../../lib/rest/queryClient";
import { notificationState } from "../../../../lib/stores/notificationState.svelte";
import { mockFetchRoutes } from "../../../helpers/fetch";
import { toastMessages } from "../../../helpers/notifications";
import { construct } from "../../../helpers/render";

beforeEach(() => {
  queryClient.clear();
  notificationState.toasts = [];
});

it("says so when nothing chosen can be exported", async () => {
  mockFetchRoutes({
    "/api/collections/presets/export": { text: null, count: 0, refused: [], warnings: [] },
  });
  await construct(() => new CollectionExport()).run({ groups: ["Films"] }, "Films");
  expect(toastMessages()).toEqual(["Nothing chosen can be exported"]);
});

it("names the file generically when the title has no letters or digits", async () => {
  mockFetchRoutes({
    "/api/collections/presets/export": { text: "{}", count: 1, refused: [], warnings: [] },
  });
  vi.stubGlobal(
    "URL",
    Object.assign(URL, { createObjectURL: () => "blob:1", revokeObjectURL() {} }),
  );
  const names: string[] = [];
  const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (
    this: HTMLAnchorElement,
  ) {
    names.push(this.download);
  });
  await construct(() => new CollectionExport()).run({ groups: ["★"] }, "★");
  click.mockRestore();
  expect(names).toEqual(["overture-collections.json"]);
});
