import { isRecord } from "../guards";

export type DisplayField = {
  key: string;
  value: string;
};

/** Every field of *record* in its own order, nested records flattened to dotted keys. */
export function dbRecordFields(record: object | null | undefined, prefix = ""): DisplayField[] {
  if (!record) return [];

  return Object.entries(record).flatMap(([key, value]) => {
    const fieldKey = prefix ? `${prefix}.${key}` : key;
    if (!isRecord(value)) {
      return [{ key: fieldKey, value: typeof value === "string" ? value : JSON.stringify(value) }];
    }

    const fields = dbRecordFields(value, fieldKey);
    return fields.length > 0 ? fields : [{ key: fieldKey, value: "{}" }];
  });
}
