import { render, screen, fireEvent } from "@testing-library/svelte";
import { tick } from "svelte";
import { describe, expect, it } from "vitest";
import VirtualListHarness from "../../../helpers/VirtualListHarness.svelte";

describe("VirtualList", () => {
  it("clamps a restored scroll offset beyond the current item range", async () => {
    render(VirtualListHarness, { props: { itemCount: 2, scrollOffset: 10_000 } });

    await tick();
    await tick();

    expect(screen.getByText("Row 0")).toBeInTheDocument();
    expect(screen.getByText("Row 1")).toBeInTheDocument();
  });

  it("leaves the scroll alone once it is gone", async () => {
    const { container, unmount } = render(VirtualListHarness, {
      props: { itemCount: 20, scrollOffset: 300 },
    });
    const list = container.querySelector(".virtual-list-wrapper")!;
    unmount();
    await tick();
    await tick();
    expect(list.scrollTop).toBe(0);
  });

  it("shows the rows scrolled to, and comes back when the list gets shorter", async () => {
    const { container, rerender } = render(VirtualListHarness, { props: { itemCount: 100 } });
    const list = container.querySelector(".virtual-list-wrapper")!;
    list.scrollTop = 74 * 50;
    await fireEvent.scroll(list);
    expect(screen.getByText("Row 50")).toBeInTheDocument();
    await rerender({ itemCount: 10 });
    await tick();
    expect(list.scrollTop).toBe(740);
    expect(screen.getByText("Row 9")).toBeInTheDocument();
  });

  it("stays where it is when it goes before it could follow its end", async () => {
    const { container, unmount } = render(VirtualListHarness, {
      props: { itemCount: 20, followEnd: true },
    });
    const list = container.querySelector(".virtual-list-wrapper")!;
    Object.defineProperty(list, "scrollHeight", { value: 1480 });
    unmount();
    await tick();
    await tick();
    expect(list.scrollTop).toBe(0);
  });
});
