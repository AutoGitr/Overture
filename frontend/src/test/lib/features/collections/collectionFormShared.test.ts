import { describe, expect, it } from "vitest";
import {
  defaultGenerator,
  withDimension,
} from "../../../../lib/features/collections/collectionFormShared.svelte";
import { dimension } from "../../../helpers/fixtures";

describe("withDimension", () => {
  const genres = dimension({ dimension: "genre", label: "Genres" });

  it("keeps the user's Most common only and adds no limit of its own", () => {
    const chosen = withDimension({ ...defaultGenerator(), top: 10 }, genres, ["movie"]);
    expect(chosen.top).toBe(10);
    expect(withDimension(defaultGenerator(), genres, ["movie"]).top).toBeNull();
  });

  it("keeps who evaluates the set's collections", () => {
    for (const smart of [false, true]) {
      expect(withDimension({ ...defaultGenerator(), smart }, genres, ["movie"]).smart).toBe(smart);
    }
  });

  it("keeps a custom set's values when it is split by them again", () => {
    const custom = dimension({ dimension: "custom", label: "Custom" });
    const heroes = { name: "Heroes", criteria: {} };
    const chosen = withDimension({ ...defaultGenerator(), custom_values: [heroes] }, custom, []);
    expect(chosen.custom_values).toEqual([heroes]);
  });
});
