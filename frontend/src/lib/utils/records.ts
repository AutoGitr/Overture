import { hasKey } from "./guards";

/** Return the keys of *record*, typed as the record's keys. */
export function keysOf<K extends string>(record: Readonly<Record<K, unknown>>): K[] {
  return Object.keys(record).filter((key) => hasKey(record, key));
}

/** A record of what *value* returns for each key of *record*. */
export function mapKeys<K extends string, V>(
  record: Readonly<Record<K, unknown>>,
  value: (key: K) => V,
): Record<K, V> {
  // eslint-disable-next-line @typescript-eslint/consistent-type-assertions -- TypeScript cannot follow an object built key by key.
  return Object.fromEntries(keysOf(record).map((key) => [key, value(key)])) as Record<K, V>;
}
