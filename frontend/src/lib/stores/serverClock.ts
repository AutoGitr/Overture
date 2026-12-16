import { createSubscriber } from "svelte/reactivity";

/**
 * The server's clock as seen from this browser.
 *
 * Job timestamps come from the server, so a running duration measured against
 * the browser's own clock is off by however far the two clocks disagree. Each
 * timestamp the server sends was taken before it arrived, so it says the
 * server's clock reads at least that now: one that waited in a busy server's
 * or browser's queue says less than a prompt one. The clock follows the
 * timestamp that says the most, so a late one never sets it back and a
 * running time never stalls.
 */
class ServerClock {
  /** Server time minus `performance.now()`, as the most telling timestamp puts it. */
  private offset = Date.now() - performance.now();
  private notify: (() => void) | undefined;

  /** Sample inside each second so scheduler jitter cannot skip a displayed second. */
  private readonly tick = createSubscriber((update) => {
    this.notify = update;
    const interval = setInterval(update, 250);
    return () => {
      clearInterval(interval);
      this.notify = undefined;
    };
  });

  /**
   * Take the time a server that has just started, or one first heard from,
   * sends: its clock may read anything, so earlier timestamps say nothing.
   */
  restart(serverTime: string): void {
    const offset = offsetOf(serverTime);
    if (offset === null) return;
    this.offset = offset;
    this.notify?.();
  }

  /** Take a timestamp the server has sent, if it says its clock reads later. */
  observe(serverTime: string): void {
    const offset = offsetOf(serverTime);
    if (offset === null || offset <= this.offset) return;
    this.offset = offset;
    this.notify?.();
  }

  /** Advance from server time without following browser wall-clock corrections. */
  get now(): number {
    this.tick();
    return this.offset + performance.now();
  }

  /** The server's current time as an ISO timestamp, for client-side job stamps. */
  isoNow(): string {
    return new Date(this.now).toISOString();
  }
}

function offsetOf(serverTime: string): number | null {
  const server = Date.parse(serverTime);
  return Number.isNaN(server) ? null : server - performance.now();
}

export const serverClock = new ServerClock();
