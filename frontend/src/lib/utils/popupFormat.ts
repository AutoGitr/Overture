// The server sends every moment as UTC; each is shown in the zone and
// language of the browser reading it, as the person's own clock shows.
const INSTANT = new Intl.DateTimeFormat(undefined, {
  year: "numeric",
  month: "short",
  day: "numeric",
  hour: "2-digit",
  minute: "2-digit",
});
const TIME_OF_DAY = new Intl.DateTimeFormat(undefined, {
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hourCycle: "h23",
});

/** A moment as a date and time on the browser's clock. */
export function formatInstant(iso: string): string {
  return INSTANT.format(new Date(iso));
}

/** A moment as a time of day to the second on the browser's clock. */
export function formatTimeOfDay(iso: string): string {
  return TIME_OF_DAY.format(new Date(iso));
}

/** Today's date on the browser's clock, as `YYYY-MM-DD`. */
export function today(): string {
  const now = new Date();
  const pad = (part: number) => String(part).padStart(2, "0");
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
}

export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
  return `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} GB`;
}

/** A length of time: "250ms", "4.5s", "2m 3s" or "1h 2m 3s", as the server's logs write it. */
export function formatDuration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || Number.isNaN(seconds) || seconds < 0) return "";
  // Rounded first, so a value just under a unit's end is shown in the next unit.
  const milliseconds = Math.round(seconds * 1000);
  if (seconds > 0 && milliseconds < 1000) return `${milliseconds}ms`;
  const tenths = Number(seconds.toFixed(1));
  if (tenths < 60) return `${tenths}s`;
  const whole = Math.floor(tenths);
  const hours = Math.floor(whole / 3600);
  const minutes = Math.floor((whole % 3600) / 60);
  const rest = `${minutes}m ${whole % 60}s`;
  return hours > 0 ? `${hours}h ${rest}` : rest;
}
