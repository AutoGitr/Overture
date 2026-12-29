import { afterEach, describe, expect, it, vi } from "vitest";
import { revealSection } from "../../../../lib/utils/collections/revealSection";

afterEach(() => document.body.replaceChildren());

describe("revealSection", () => {
  it("keeps only the latest of two sections asked for at once in place", async () => {
    const first = document.createElement("section");
    first.id = "first";
    const second = document.createElement("section");
    second.id = "second";
    document.body.append(first, second);
    const observe = vi.spyOn(ResizeObserver.prototype, "observe");

    await Promise.all([revealSection("first"), revealSection("second")]);

    expect(observe).toHaveBeenCalledWith(second);
    expect(observe).not.toHaveBeenCalledWith(first);
  });

  it("does nothing for a section the page does not show", async () => {
    const observe = vi.spyOn(ResizeObserver.prototype, "observe");
    await revealSection("missing");
    expect(observe).not.toHaveBeenCalled();
  });

  it("scrolls the area around it, adding the space a late section lacks below", async () => {
    const scroller = document.createElement("div");
    scroller.style.overflowY = "auto";
    const container = document.createElement("div");
    const section = document.createElement("section");
    section.id = "late";
    section.tabIndex = -1;
    container.append(section);
    scroller.append(container);
    document.body.append(scroller);
    vi.spyOn(scroller, "getBoundingClientRect").mockReturnValue({ top: 50 } as DOMRect);
    vi.spyOn(section, "getBoundingClientRect").mockReturnValue({ top: 450 } as DOMRect);
    Object.defineProperties(scroller, {
      scrollHeight: { value: 900 },
      clientHeight: { value: 600 },
    });

    await revealSection("late");

    expect(scroller.scrollTop).toBe(400);
    // 400px to scroll, of which the page has 300.
    expect(container.style.paddingBlockEnd).toBe("100px");
    expect(section).toHaveFocus();
  });
});
