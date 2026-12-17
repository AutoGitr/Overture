import { describe, expect, it } from "vitest";

import { hasKey, isNumber, isOneOf, isRecord } from "../../../lib/utils/guards";
import { parsedJson } from "../../../lib/utils/json";

describe("guards", () => {
  it("takes an object as a record, and neither an array nor null", () => {
    expect([{}, [], null, "text"].map(isRecord)).toEqual([true, false, false, false]);
  });

  it("finds a record's own keys, not those every object inherits", () => {
    const record = { poster: 1 };
    expect(hasKey(record, "poster")).toBe(true);
    expect(hasKey(record, "toString")).toBe(false);
  });

  it("takes only finite numbers", () => {
    expect([1, NaN, Infinity, "1"].map(isNumber)).toEqual([true, false, false, false]);
  });

  it("takes only the values a list allows", () => {
    expect(["poster", "toString", 1].map(isOneOf(["poster"]))).toEqual([true, false, false]);
  });
});

describe("parsedJson", () => {
  it("reads JSON, and is null for text that is none", () => {
    expect(parsedJson('{"a":1}')).toEqual({ a: 1 });
    expect(parsedJson("{")).toBeNull();
  });
});
