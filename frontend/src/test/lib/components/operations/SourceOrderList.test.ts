import { fireEvent, render, screen } from "@testing-library/svelte";
import { describe, expect, it, vi } from "vitest";
import SourceOrderList from "../../../../lib/components/operations/SourceOrderList.svelte";

const labels = { tmdb: "TMDB", fanart: "Fanart.tv", overturedb: "OvertureDB" };

function renderList(overrides: { unavailable?: Record<string, string>; required?: string[] } = {}) {
  const ontoggle = vi.fn();
  const onmove = vi.fn();
  render(SourceOrderList, {
    sourceOrder: ["tmdb", "fanart", "overturedb"],
    selectedSources: ["tmdb", "overturedb"],
    labels,
    ontoggle,
    onmove,
    ...overrides,
  });
  return { ontoggle, onmove };
}

const row = (label: string) => screen.getByText(label).closest<HTMLElement>("[role=listitem]")!;
const handle = (label: string) => row(label).querySelector<HTMLButtonElement>("button")!;

/** Lay the rows out 40px apart, as the browser would. */
function layOutRows() {
  for (const [index, element] of screen.getAllByRole("listitem").entries()) {
    element.getBoundingClientRect = () => DOMRect.fromRect({ y: index * 40, height: 40 });
  }
}

describe("SourceOrderList", () => {
  it("lists the sources in order with their selection", async () => {
    const { ontoggle } = renderList();

    expect(screen.getAllByRole("listitem").map((item) => item.textContent.trim())).toEqual([
      "TMDB",
      "Fanart.tv",
      "OvertureDB",
    ]);
    expect(screen.getByRole("checkbox", { name: "TMDB" })).toBeChecked();
    expect(screen.getByRole("checkbox", { name: "Fanart.tv" })).not.toBeChecked();

    await fireEvent.click(screen.getByRole("checkbox", { name: "Fanart.tv" }));
    expect(ontoggle).toHaveBeenCalledWith("fanart");
  });

  it("shows a required entry as a place in the order, with no switch", () => {
    renderList({ required: ["fanart"] });

    expect(screen.queryByRole("checkbox", { name: "Fanart.tv" })).toBeNull();
    expect(row("Fanart.tv")).toHaveTextContent("Fanart.tv");
    expect(handle("Fanart.tv")).toBeEnabled();
  });

  it("keeps an unavailable source off and fixed, and says why", () => {
    renderList({ unavailable: { overturedb: "enable OvertureDB first" } });

    const checkbox = screen.getByRole("checkbox", { name: /OvertureDB/ });
    expect(checkbox).toBeDisabled();
    expect(checkbox).not.toBeChecked();
    expect(row("OvertureDB")).toHaveTextContent("enable OvertureDB first");
    expect(handle("OvertureDB")).toBeDisabled();
  });

  it("moves a source dragged by its handle once the pointer has really moved", async () => {
    const { onmove } = renderList();
    layOutRows();
    const grip = handle("OvertureDB");

    await fireEvent.pointerDown(grip, { button: 0, pointerId: 1, clientY: 100 });
    await fireEvent.pointerMove(grip, { pointerId: 1, clientY: 95 });
    expect(onmove).not.toHaveBeenCalled();

    await fireEvent.pointerMove(grip, { pointerId: 1, clientY: 10 });
    expect(onmove).toHaveBeenCalledWith("overturedb", "tmdb");

    await fireEvent.pointerUp(grip, { pointerId: 1 });
    await fireEvent.pointerMove(grip, { pointerId: 1, clientY: 50 });
    expect(onmove).toHaveBeenCalledOnce();
  });

  it("ignores pointers other than the primary button", async () => {
    const { onmove } = renderList();
    layOutRows();
    const grip = handle("OvertureDB");

    await fireEvent.pointerDown(grip, { button: 2, pointerId: 1, clientY: 100 });
    await fireEvent.pointerMove(grip, { pointerId: 1, clientY: 10 });

    expect(onmove).not.toHaveBeenCalled();
  });

  it("moves a source past its enabled neighbour with the arrow keys", async () => {
    const { onmove } = renderList({ unavailable: { fanart: "off" } });

    await fireEvent.keyDown(screen.getByRole("button", { name: "Move TMDB" }), {
      key: "ArrowDown",
    });
    await fireEvent.keyDown(screen.getByRole("button", { name: "Move TMDB" }), { key: "ArrowUp" });

    expect(onmove.mock.calls).toEqual([["tmdb", "overturedb"]]);
  });

  it("leaves every key but the vertical arrows alone", async () => {
    const { onmove } = renderList();

    expect(await fireEvent.keyDown(handle("TMDB"), { key: "ArrowRight" })).toBe(true);

    expect(onmove).not.toHaveBeenCalled();
  });

  it("never drags a source onto the place of one that is off", async () => {
    const { onmove } = renderList({ unavailable: { overturedb: "enable OvertureDB first" } });
    layOutRows();

    await fireEvent.pointerDown(handle("TMDB"), { button: 0, pointerId: 1, clientY: 10 });
    await fireEvent.pointerMove(handle("TMDB"), { pointerId: 1, clientY: 100 });
    await fireEvent.pointerMove(handle("TMDB"), { pointerId: 1, clientY: 500 });

    expect(onmove).not.toHaveBeenCalled();
  });

  it("keeps a pointer's drag when another pointer lets go", async () => {
    const { onmove } = renderList();
    layOutRows();
    const grip = handle("OvertureDB");

    await fireEvent.pointerDown(grip, { button: 0, pointerId: 1, clientY: 100 });
    await fireEvent.pointerUp(grip, { pointerId: 2 });
    await fireEvent.pointerMove(grip, { pointerId: 1, clientY: 10 });

    expect(onmove).toHaveBeenCalledWith("overturedb", "tmdb");
  });
});
