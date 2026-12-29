import { expect, it } from "vitest";
import { choosableCollections, groupOptions } from "../../../lib/features/collectionGroups.svelte";
import { mockFetchRoutes } from "../../helpers/fetch";
import { collection } from "../../helpers/fixtures";
import { construct } from "../../helpers/render";

it("lists each group once by name, with the one held", () => {
  expect(groupOptions(["Weekend", "Films"], "Films").map((option) => option.value)).toEqual([
    "Films",
    "Weekend",
  ]);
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
