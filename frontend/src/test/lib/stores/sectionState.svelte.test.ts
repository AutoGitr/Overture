import { describe, expect, it } from "vitest";
import { SectionView } from "../../../lib/stores/sectionState.svelte";

describe("SectionView", () => {
  it("remembers each named view's sections apart", () => {
    new SectionView(() => false, "movie").setOpen("Members", true);
    const show = new SectionView(() => true, "show");
    show.setOpen("Members", false);
    show.setOpen("Settings", false);

    expect(new SectionView(() => false, "movie").isOpen("Members")).toBe(true);
    expect(new SectionView(() => true, "show").isOpen("Members")).toBe(false);
  });

  it("forgets an unnamed view's sections with the view", () => {
    const view = new SectionView(() => false);
    view.setOpen("Members", true);
    expect(view.isOpen("Members")).toBe(true);
    expect(new SectionView(() => false).isOpen("Members")).toBe(false);
  });
});
