import { describe, expect, it } from "vitest";
import { distanceBand } from "../../../../lib/utils/artwork/matchDistance";

describe("match distances", () => {
  it("bands a candidate's distance as it bands a match threshold", () => {
    expect([3, 4, 7, 8].map((distance) => distanceBand(distance).tone)).toEqual([
      "success",
      "warning",
      "warning",
      "danger",
    ]);
  });
});
