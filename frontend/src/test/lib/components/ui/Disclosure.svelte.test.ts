import { fireEvent, render, screen } from "@testing-library/svelte";
import { createRawSnippet } from "svelte";
import { describe, expect, it, vi } from "vitest";
import Disclosure from "../../../../lib/components/ui/Disclosure.svelte";

describe("Disclosure", () => {
  it("opens for an invalid control in its closed body, and stays open for another", async () => {
    const props = $state({
      title: "Advanced",
      open: false,
      ontoggle: vi.fn((open: boolean) => (props.open = open)),
      children: createRawSnippet(() => ({ render: () => '<input aria-label="Limit" required>' })),
    });
    render(Disclosure, props);
    const input = screen.getByLabelText("Limit");

    await fireEvent(input, new Event("invalid"));
    expect(screen.getByRole("button", { name: "Advanced" })).toHaveAttribute(
      "aria-expanded",
      "true",
    );

    await fireEvent(input, new Event("invalid"));
    expect(props.ontoggle).toHaveBeenCalledOnce();
  });
});
