/**
 * The server's `TZ`, which cron expressions are written in.
 *
 * Each realtime snapshot names it. Moments are shown on the browser's own
 * clock; only a cron expression, read by the server, is in this zone.
 */
class ServerZone {
  /** The IANA zone name; `null` until the first snapshot arrives. */
  current = $state<string | null>(null);
}

export const serverZone = new ServerZone();
