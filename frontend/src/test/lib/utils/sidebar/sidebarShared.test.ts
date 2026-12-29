import { UNMANAGED_GROUP } from "../../../../generated/settings";
import { describe, expect, it } from "vitest";
import {
  catalogStatus,
  inCollectionGroup,
  rowsToPreload,
  statusTone,
  sidebarGroupNames,
} from "../../../../lib/utils/sidebar/sidebarShared";
import { catalogRow, collection } from "../../../helpers/fixtures";

describe("catalog badge status", () => {
  it("uses the same selections for detail and sidebar tones", () => {
    const entry = catalogRow({
      media_type: "show",
      poster_url: "https://images.test/poster.jpg",
      background_url: "https://images.test/background.jpg",
    });
    expect(catalogStatus(entry).art).toBe("warning");
    expect(catalogStatus({ ...entry, season_posters: 1 })).toEqual(
      catalogStatus({
        ...entry,
        seasons: [{ season_num: 1, poster_url: "https://images.test/season.jpg" }],
      }),
    );
    expect(catalogStatus({ ...entry, season_posters: 1 }).art).toBe("success");
  });

  it("counts a title OvertureDB says has no theme as settled", () => {
    expect(catalogStatus(catalogRow({ no_theme: true })).theme).toBe("success");
    expect(catalogStatus(catalogRow({ no_theme: false })).theme).toBe("danger");
  });
});

describe("status tones", () => {
  it("shows the backend's asset status as a tone, or downloading while a job runs", () => {
    expect(statusTone("complete", false)).toBe("success");
    expect(statusTone("partial", false)).toBe("warning");
    expect(statusTone("missing", false)).toBe("danger");
    expect(statusTone("complete", true)).toBe("downloading");
  });
});

describe("sidebar thumbnail preloading", () => {
  const rows = (count: number) => Array.from({ length: count }, (_, position) => position);

  it("covers two screens past the mounted rows, below first, nearest first", () => {
    // Rows 100-104 on screen, so rows 80-124 are mounted (20 overscan each way).
    expect(rowsToPreload(rows(1000), 100, 105)).toEqual([
      125, 126, 127, 128, 129, 130, 131, 132, 133, 134, 79, 78, 77, 76, 75, 74, 73, 72, 71, 70,
    ]);
  });

  it("stays inside the list", () => {
    expect(rowsToPreload(rows(35), 0, 10)).toEqual([30, 31, 32, 33, 34]);
    expect(rowsToPreload([], 0, 0)).toEqual([]);
  });
});

describe("inCollectionGroup", () => {
  it("puts collections without rules in the virtual Unmanaged group", () => {
    const imported = { collection_group: "Weekend", managed: false };
    const managed = { collection_group: "Weekend", managed: true };
    expect(inCollectionGroup(imported, "Unmanaged")).toBe(true);
    expect(inCollectionGroup(managed, "Unmanaged")).toBe(false);
    expect(inCollectionGroup(imported, "Weekend")).toBe(false);
    expect(inCollectionGroup(managed, "Weekend")).toBe(true);
  });
});

describe("sidebarGroupNames", () => {
  it("lists saved groups and those collections name, and the unmanaged last", () => {
    const saved = [{ name: "Weekend", set: null }] as unknown as Parameters<
      typeof sidebarGroupNames
    >[0];
    const managed = [
      collection({ managed: true, collection_group: "Sagas" }),
      collection({ managed: true, collection_group: "" }),
    ];
    const names = sidebarGroupNames(saved, managed);
    expect(new Set(names)).toEqual(new Set(["Weekend", "Sagas"]));
    expect(sidebarGroupNames(saved, [...managed, collection({ managed: false })]).at(-1)).toBe(
      UNMANAGED_GROUP,
    );
  });
});
