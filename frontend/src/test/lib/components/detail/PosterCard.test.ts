import Film from "@lucide/svelte/icons/film";
import { fireEvent, render, screen } from "@testing-library/svelte";
import { expect, it, vi } from "vitest";
import PosterCard from "../../../../lib/components/detail/PosterCard.svelte";

it("opens the title it shows", async () => {
  const onselect = vi.fn();
  render(PosterCard, { title: "Alien", icon: Film, src: null, meta: "1979", onselect });

  await fireEvent.click(screen.getByRole("button", { name: /Alien/ }));

  expect(onselect).toHaveBeenCalledOnce();
});
