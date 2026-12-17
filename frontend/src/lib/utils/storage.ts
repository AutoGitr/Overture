import { parsedJson } from "./json";
import { isNumber, isOneOf, isString } from "./guards";

type StorageKind = "local" | "session";

function getStorage(kind: StorageKind): Storage {
  return kind === "local" ? localStorage : sessionStorage;
}

/** Turns a stored value into one to use; nothing stored, or nothing readable, is null. */
export type Reader<T> = (stored: unknown) => T;

export const flag =
  (fallback: boolean): Reader<boolean> =>
  (stored) =>
    typeof stored === "boolean" ? stored : fallback;

export const text =
  (fallback: string): Reader<string> =>
  (stored) =>
    isString(stored) ? stored : fallback;

export const amount =
  (fallback: number): Reader<number> =>
  (stored) =>
    isNumber(stored) ? stored : fallback;

export const choice =
  <T extends string>(allowed: readonly T[], fallback: NoInfer<T>): Reader<T> =>
  (stored) =>
    stringOption(stored, allowed, fallback);

/** The entries of a stored list that *valid* accepts. */
export const listOf =
  <T>(valid: (entry: unknown) => entry is T, fallback: T[]): Reader<T[]> =>
  (stored) =>
    Array.isArray(stored) ? stored.filter(valid) : fallback;

function storedJson(key: string, kind: StorageKind): unknown {
  try {
    return parsedJson(getStorage(kind).getItem(key) ?? "");
  } catch {
    // Storage can be blocked.
    return null;
  }
}

/** What *read* makes of the JSON stored under *key*. */
export function readJson<T>(key: string, read: Reader<T>, kind: StorageKind = "local"): T {
  return read(storedJson(key, kind));
}

export function writeJson(key: string, value: unknown, kind: StorageKind = "local"): void {
  try {
    getStorage(kind).setItem(key, JSON.stringify(value));
  } catch {
    // Preferences remain usable when storage is blocked or full.
  }
}

/** Replace *value* with *replacement* in the list of names stored under *key*. */
export function renameInStoredList(key: string, value: string, replacement: string): void {
  const stored = readJson(key, listOf(isString, []));
  if (stored.includes(value)) {
    writeJson(key, [...new Set(stored.map((entry) => (entry === value ? replacement : entry)))]);
  }
}

/** *value* when it is one of *allowed*, as stored JSON names a choice, else *fallback*. */
export function stringOption<T extends string>(
  value: unknown,
  allowed: readonly T[],
  fallback: NoInfer<T>,
): T {
  return isOneOf(allowed)(value) ? value : fallback;
}
