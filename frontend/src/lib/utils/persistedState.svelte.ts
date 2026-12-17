import { keysOf } from "./records";
import { readJson, writeJson, type Reader } from "./storage";

/** A reactive settings object plus the one call that writes it back. */
export type PersistedState<TValues> = TValues & { save: () => void };

/**
 * Declare a group of browser-persisted settings as one reactive object, each
 * with what reads its stored value.
 *
 * Persistence is explicit: call `save()` when the values are ready to be
 * written. Callers that load asynchronously can therefore avoid overwriting
 * stored settings with defaults before the real values arrive.
 *
 * The reserved field name `save` cannot be persisted.
 */
export function persistedState<TValues extends Record<string, unknown>>(
  prefix: string,
  fields: { [K in keyof TValues & string]: Reader<TValues[K]> },
): PersistedState<TValues> {
  const names = keysOf(fields);
  const storageKey = (name: string) => `${prefix}_${name}`;
  const values = $state(
    // eslint-disable-next-line @typescript-eslint/consistent-type-assertions -- TypeScript cannot follow an object built key by key.
    Object.fromEntries(
      names.map((name) => [name, readJson(storageKey(name), fields[name])]),
    ) as TValues,
  );
  const save = () => {
    for (const name of names) writeJson(storageKey(name), values[name]);
  };
  return Object.assign(values, { save });
}
