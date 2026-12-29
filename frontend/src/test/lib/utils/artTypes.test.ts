import { describe, expect, it } from "vitest";
import { artSlot, assetsInScope, slotArtType, slotSeason } from "../../../lib/utils/artTypes";

it.each([
  ["poster", null, "poster"],
  ["background", null, "background"],
  ["season_poster", null, "seasons"],
  ["season_poster", 0, "season:0"],
] as const)("names the slot of a %s of season %s", (artType, seasonNum, slot) => {
  expect(artSlot(artType, seasonNum)).toBe(slot);
  expect(slotArtType(slot)).toBe(artType);
  expect(slotSeason(slot)).toBe(seasonNum);
});

describe("assetsInScope", () => {
  it("keeps nothing when the scope selects nothing", () => {
    expect(
      assetsInScope(["poster", "season_poster"], { hasSelection: false, hasShows: true }),
    ).toEqual([]);
  });

  it("keeps every chosen asset when the scope reaches shows", () => {
    expect(
      assetsInScope(["poster", "season_poster", "theme"], { hasSelection: true, hasShows: true }),
    ).toEqual(["poster", "season_poster", "theme"]);
  });

  it("drops season artwork when the scope reaches no shows", () => {
    expect(
      assetsInScope(["poster", "season_poster", "theme"], { hasSelection: true, hasShows: false }),
    ).toEqual(["poster", "theme"]);
  });
});
