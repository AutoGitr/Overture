import { vi } from "vitest";

type Watched = { near: (isIntersecting: boolean) => void };

/**
 * Replace the observer of what nears the view: it reports each element as it is
 * watched, or else once a test says so through those returned.
 */
export function observeNear({ atOnce }: { atOnce: boolean }): Watched[] {
  const watching: Watched[] = [];
  vi.stubGlobal(
    "IntersectionObserver",
    class {
      readonly near: (isIntersecting: boolean) => void;
      constructor(report: (entries: { isIntersecting: boolean }[]) => void) {
        this.near = (isIntersecting) => report([{ isIntersecting }]);
      }
      observe() {
        if (atOnce) this.near(true);
        else watching.push(this);
      }
      disconnect() {}
    },
  );
  return watching;
}

/**
 * Without a layout engine no element has a size, so this reports none until a
 * test gives one through {@link reportWidth}.
 */
export class ReportedResizeObserver implements ResizeObserver {
  static readonly watched = new Map<Element, ReportedResizeObserver>();
  readonly report: ResizeObserverCallback;

  constructor(report: ResizeObserverCallback) {
    this.report = report;
  }
  observe(target: Element): void {
    ReportedResizeObserver.watched.set(target, this);
  }
  unobserve(target: Element): void {
    ReportedResizeObserver.watched.delete(target);
  }
  disconnect(): void {
    ReportedResizeObserver.watched.clear();
  }
}

/** Report that the watched *target* is now *width* pixels wide. */
export function reportWidth(target: Element, width: number): void {
  const observer = ReportedResizeObserver.watched.get(target);
  if (!observer) throw new Error("Nothing watches the size of this element");
  const contentRect = DOMRect.fromRect({ width });
  observer.report(
    [
      {
        target,
        contentRect,
        borderBoxSize: [],
        contentBoxSize: [],
        devicePixelContentBoxSize: [],
      },
    ],
    observer,
  );
}
