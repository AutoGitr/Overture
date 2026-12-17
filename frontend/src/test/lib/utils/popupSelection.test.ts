import { describe, expect, it } from "vitest";
import {
  allValuesSelected,
  availableChoice,
  chooseEveryCollection,
  filterAvailableValues,
  selectedValuesForAll,
  toggleCollectionGroup,
  toggleSelectedValue,
  chosenTitles,
} from "../../../lib/utils/popupSelection";

const collections = [
  { id: 1, title: "Alien", group: "Sagas" },
  { id: 2, title: "Pixar", group: "Studios" },
];

describe("popup selection helpers", () => {
  it("restores only available values and toggles without mutation", () => {
    const selected = ["movie", "removed"];

    expect(filterAvailableValues(selected, ["movie", "show"])).toEqual(["movie"]);
    expect(toggleSelectedValue(selected, "show")).toEqual(["movie", "removed", "show"]);
    expect(toggleSelectedValue(selected, "movie")).toEqual(["removed"]);
    expect(selected).toEqual(["movie", "removed"]);
  });

  it("selects and clears all values while treating an empty list as unselected", () => {
    expect(selectedValuesForAll(true, ["movie", "show"])).toEqual(["movie", "show"]);
    expect(selectedValuesForAll(false, ["movie", "show"])).toEqual([]);
    expect(allValuesSelected(["movie", "show"], ["movie", "show"])).toBe(true);
    expect(allValuesSelected([], [])).toBe(false);
  });

  it("counts every collection as every group chosen", () => {
    const available = ["Decades", "Sagas", "Studios"];
    const sagas = { all: false, groups: ["Sagas"], ids: [] };

    expect(
      toggleCollectionGroup(chooseEveryCollection(true), "Decades", available, collections),
    ).toEqual({ all: false, groups: ["Sagas", "Studios"], ids: [] });
    expect(toggleCollectionGroup(sagas, "Sagas", available, collections)).toEqual(
      chooseEveryCollection(false),
    );
    expect(sagas).toEqual({ all: false, groups: ["Sagas"], ids: [] });
  });

  it("takes a group's collections into the group, so unticking it leaves none behind", () => {
    const single = { all: false, groups: [], ids: [1, 2] };

    const grouped = toggleCollectionGroup(single, "Sagas", ["Sagas"], collections);
    expect(grouped).toEqual({ all: false, groups: ["Sagas"], ids: [2] });
    expect(toggleCollectionGroup(grouped, "Sagas", ["Sagas"], collections)).toEqual({
      all: false,
      groups: [],
      ids: [2],
    });
  });

  it("restores a collection choice without what no longer exists", () => {
    expect(
      availableChoice(
        { all: false, groups: ["Sagas", "gone"], ids: [1, 2, 9] },
        ["Sagas"],
        collections,
      ),
    ).toEqual({ all: false, groups: ["Sagas"], ids: [2] });
    expect(availableChoice({ all: true, groups: [], ids: [2] }, [], collections)).toEqual(
      chooseEveryCollection(true),
    );
  });

  it("names the chosen collections that still exist", () => {
    expect(chosenTitles([2, 9], collections)).toEqual(["Pixar"]);
    expect(chosenTitles(null, collections)).toEqual([]);
  });
});
