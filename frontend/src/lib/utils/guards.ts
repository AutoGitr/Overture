/** Type guards for values whose type is only known once they are checked. */

export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** Whether *record* itself has *key*, which a name every object inherits is not. */
export function hasKey<K extends string>(
  record: Readonly<Record<K, unknown>>,
  key: string,
): key is K {
  return Object.hasOwn(record, key);
}

export function isString(value: unknown): value is string {
  return typeof value === "string";
}

export function isNumber(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

/** A guard for the values *allowed* lists. */
export function isOneOf<T extends string>(allowed: readonly T[]) {
  return (value: unknown): value is T => allowed.some((entry) => entry === value);
}
