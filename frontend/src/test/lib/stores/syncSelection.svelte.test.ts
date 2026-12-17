import { beforeEach, describe, expect, it } from "vitest";
import { syncSelection } from "../../../lib/stores/syncSelection.svelte";

describe("syncSelection", () => {
  beforeEach(() => syncSelection.restore());

  it("restores the saved choice without IDs that are none", () => {
    syncSelection.collections = { all: false, groups: ["Sagas", "Films"], ids: [1] };
    syncSelection.save(["movies"]);
    localStorage.setItem("syncPopup_collectionIds", JSON.stringify([1, "2", null]));

    syncSelection.restore();

    expect(syncSelection.libraries).toEqual(["movies"]);
    expect(syncSelection.collections).toEqual({ all: false, groups: ["Sagas", "Films"], ids: [1] });
  });

  it("keeps a renamed group chosen, now and for the next visit", () => {
    syncSelection.collections = { all: false, groups: ["Sagas", "Films"], ids: [] };
    syncSelection.save([]);

    syncSelection.renameGroup("Films", "Movies");

    expect(syncSelection.collections.groups).toEqual(["Sagas", "Movies"]);
    syncSelection.restore();
    expect(syncSelection.collections.groups).toEqual(["Sagas", "Movies"]);
  });
});
