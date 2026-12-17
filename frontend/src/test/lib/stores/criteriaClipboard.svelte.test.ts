import { expect, it } from "vitest";
import { criteriaClipboard } from "../../../lib/stores/criteriaClipboard.svelte";

it("fits nowhere while nothing is copied", () => {
  expect(criteriaClipboard.fits({} as Parameters<typeof criteriaClipboard.fits>[0])).toBe(false);
});
