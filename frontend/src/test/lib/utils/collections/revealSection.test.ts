import { afterEach, describe, expect, it, vi } from "vitest";
import { revealSection } from "../../../../lib/utils/collections/revealSection";

function collapsedPart(id: string) {
  const toggle = document.createElement("button");
  toggle.setAttribute("aria-controls", `${id}-body`);
  toggle.setAttribute("aria-expanded", "false");
  toggle.addEventListener("click", () => toggle.setAttribute("aria-expanded", "true"));
  const body = document.createElement("div");
  body.id = `${id}-body`;
  return { toggle, body };
}

afterEach(() => document.body.replaceChildren());

describe("revealSection", () => {
  it("opens only the section's own collapsed parts and focuses it", async () => {
    const section = document.createElement("section");
    section.id = "form-settings";
    section.tabIndex = -1;
    const own = collapsedPart("own");
    const nested = collapsedPart("nested");
    own.body.append(nested.toggle, nested.body);
    section.append(own.toggle, own.body);
    const other = document.createElement("section");
    const elsewhere = collapsedPart("elsewhere");
    other.append(elsewhere.toggle, elsewhere.body);
    document.body.append(other, section);
    const observe = vi.spyOn(ResizeObserver.prototype, "observe");

    await revealSection("form-settings");

    expect(own.toggle).toHaveAttribute("aria-expanded", "true");
    expect(nested.toggle).toHaveAttribute("aria-expanded", "false");
    expect(elsewhere.toggle).toHaveAttribute("aria-expanded", "false");
    expect(section).toHaveFocus();
    expect(observe).toHaveBeenCalledWith(section);
  });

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
});
