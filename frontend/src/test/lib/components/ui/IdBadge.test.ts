import { fireEvent, render, screen } from "@testing-library/svelte";
import { createRawSnippet } from "svelte";
import { describe, expect, it, vi } from "vitest";
import IdBadge from "../../../../lib/components/ui/IdBadge.svelte";

const children = createRawSnippet(() => ({ render: () => "<svg></svg>" }));

describe("IdBadge", () => {
  it("names a link drawn as an icon by its title", () => {
    render(IdBadge, { href: "https://example.com/", title: "Open example", children });

    expect(screen.getByRole("link", { name: "Open example" })).toHaveAttribute(
      "href",
      "https://example.com/",
    );
  });

  it("names a link drawn as a logo by the logo's text", async () => {
    const onclick = vi.fn((event: MouseEvent) => event.preventDefault());
    render(IdBadge, {
      href: "https://example.com/",
      onclick,
      title: "Open example",
      icon: "/logo.svg",
      alt: "Example",
    });

    const link = screen.getByRole("link", { name: "Example" });
    expect(link).toHaveAttribute("title", "Open example");
    await fireEvent.click(link);
    expect(onclick).toHaveBeenCalledOnce();
  });

  it("is a button when it selects something here", async () => {
    const onselect = vi.fn();
    render(IdBadge, { title: "Show record", children, onselect });

    await fireEvent.click(screen.getByRole("button", { name: "Show record" }));

    expect(onselect).toHaveBeenCalledOnce();
  });
});
