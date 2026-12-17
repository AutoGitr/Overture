import { fireEvent, render, screen } from "@testing-library/svelte";
import { createRawSnippet } from "svelte";
import { describe, expect, it, vi } from "vitest";
import DetailPanelBase from "../../../../lib/components/detail/DetailPanelBase.svelte";

const html = (markup: string) => createRawSnippet(() => ({ render: () => markup }));

function renderPanel(overrides: Record<string, unknown> = {}) {
  render(DetailPanelBase, {
    subjectKey: 1,
    title: "Alien",
    posterUrl: null,
    badges: html("<span></span>"),
    content: html("<p>Content</p>"),
    tabs: html(
      `<div>
        <button role="tab">Art</button><button>Clear art</button>
        <button role="tab">Themes</button><button role="tab">Settings</button>
      </div>`,
    ),
    ...overrides,
  });
}

const tab = (name: string) => screen.getByRole("tab", { name });

describe("DetailPanelBase", () => {
  it("opens the tabs of a row by arrow, Home and End, round its ends", async () => {
    renderPanel();
    tab("Art").focus();
    for (const [from, key, to] of [
      ["Art", "ArrowLeft", "Settings"],
      ["Settings", "ArrowRight", "Art"],
      ["Art", "ArrowRight", "Themes"],
      ["Themes", "End", "Settings"],
      ["Settings", "Home", "Art"],
    ] as const) {
      const opened = vi.fn();
      tab(to).addEventListener("click", () => void opened(), { once: true });
      await fireEvent.keyDown(tab(from), { key });
      expect(tab(to)).toHaveFocus();
      expect(opened).toHaveBeenCalledOnce();
    }
  });

  it("leaves other keys, and the buttons between the tabs, alone", async () => {
    renderPanel();
    expect(await fireEvent.keyDown(tab("Art"), { key: "x" })).toBe(true);
    expect(
      await fireEvent.keyDown(screen.getByRole("button", { name: "Clear art" }), {
        key: "ArrowRight",
      }),
    ).toBe(true);
  });

  it("shows a summary under the title", () => {
    renderPanel({ summary: "In space no one can hear you scream." });
    expect(screen.getByText("In space no one can hear you scream.")).toBeInTheDocument();
  });
});
