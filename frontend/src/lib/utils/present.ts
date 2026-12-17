/** Return *value*, which the server's own rules guarantee although its type does not. */
export function present<T>(value: T | null | undefined, what: string): T {
  if (value == null) throw new Error(`${what} is missing`);
  return value;
}
