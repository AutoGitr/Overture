import { expect, it } from "vitest";
import { present } from "../../../lib/utils/present";

it("returns a value as it is, and names one that is missing", () => {
  expect(present(0, "The count")).toBe(0);
  expect(() => present(undefined, "The run's end")).toThrow("The run's end is missing");
});
