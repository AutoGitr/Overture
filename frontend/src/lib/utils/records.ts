/** Return the keys of *record*, typed as the record's keys. */
export function keysOf<K extends string>(record: Record<K, unknown>): K[] {
  // Object.keys widens to string[]; a Record's own keys are exactly K.
  // eslint-disable-next-line no-restricted-syntax -- This is the one place that narrows them.
  return Object.keys(record) as K[];
}

/** A record of what *value* returns for each key of *record*. */
export function mapKeys<K extends string, V>(
  record: Record<K, unknown>,
  value: (key: K) => V,
): Record<K, V> {
  return Object.fromEntries(keysOf(record).map((key) => [key, value(key)])) as Record<K, V>;
}
