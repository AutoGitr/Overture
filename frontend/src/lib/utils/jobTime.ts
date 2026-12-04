/** Return elapsed whole seconds from `startedAt` to `end` (a timestamp or epoch milliseconds). */
export function elapsedSeconds(startedAt: string, end: string | number): number {
  const start = Date.parse(startedAt);
  const finish = typeof end === "number" ? end : Date.parse(end);
  return Number.isNaN(start) || Number.isNaN(finish)
    ? 0
    : Math.max(0, Math.floor((finish - start) / 1000));
}
