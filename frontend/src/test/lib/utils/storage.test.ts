import { describe, expect, it, vi } from "vitest";
import { isNumber, isString } from "../../../lib/utils/guards";
import {
  amount,
  choice,
  flag,
  listOf,
  readJson,
  renameInStoredList,
  text,
  writeJson,
  type Reader,
} from "../../../lib/utils/storage";

describe("JSON storage", () => {
  it("isolates local and session preferences", () => {
    writeJson("key", "local");
    writeJson("key", "session", "session");
    expect(readJson("key", text(""))).toBe("local");
    expect(readJson("key", text(""), "session")).toBe("session");
  });

  it.each([
    ["a flag", flag(true), false],
    ["a number", amount(0), 42],
    ["a text", text(""), "days"],
    ["a choice", choice(["hours", "days"], "hours"), "days"],
    ["a list", listOf(isString, []), ["poster"]],
  ])("round-trips %s as JSON", (_label, read: Reader<unknown>, value) => {
    writeJson("value", value);
    expect(readJson("value", read)).toEqual(value);
  });

  it.each([
    ["text that is no JSON", "{", text("dark"), "dark"],
    ["a text for a flag", '"false"', flag(true), true],
    ["null for a list", "null", listOf(isString, ["a"]), ["a"]],
    ["an object for a list", "{}", listOf(isString, []), []],
    ["a number past every bound", "1e999", amount(12), 12],
    ["a choice not offered", '"weeks"', choice(["hours", "days"], "hours"), "hours"],
  ])("falls back for %s", (_label, raw, read: Reader<unknown>, fallback) => {
    localStorage.setItem("value", raw);
    expect(readJson("value", read)).toEqual(fallback);
  });

  it("keeps only a list's valid entries", () => {
    writeJson("value", [1, "a", null]);
    expect(readJson("value", listOf(isString, []))).toEqual(["a"]);
    expect(readJson("value", listOf(isNumber, []))).toEqual([1]);
  });

  it("falls back for missing preferences", () => {
    expect(readJson("missing", amount(12))).toBe(12);
  });

  it("degrades to fallbacks when storage access throws", () => {
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new Error("blocked");
    });
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new Error("blocked");
    });
    expect(readJson("key", text("fallback"))).toBe("fallback");
    expect(() => writeJson("key", "value")).not.toThrow();
  });

  it("tolerates values that cannot be serialized", () => {
    const value: Record<string, unknown> = {};
    value.self = value;
    expect(() => writeJson("circular", value)).not.toThrow();
  });

  it("renames a stored name once, leaving lists without it alone", () => {
    writeJson("groups", ["Weekend", "Evenings", "Other"]);
    renameInStoredList("groups", "Weekend", "Evenings");
    expect(readJson("groups", listOf(isString, []))).toEqual(["Evenings", "Other"]);

    writeJson("others", ["Other"]);
    renameInStoredList("others", "Weekend", "Evenings");
    expect(readJson("others", listOf(isString, []))).toEqual(["Other"]);
  });
});
