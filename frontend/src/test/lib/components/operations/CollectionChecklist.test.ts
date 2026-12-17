import { fireEvent, render, screen } from "@testing-library/svelte";
import { expect, it, vi } from "vitest";
import CollectionChecklist from "../../../../lib/components/operations/CollectionChecklist.svelte";

it("chooses nothing until told, and finds a collection by its title", async () => {
  const onchange = vi.fn();
  render(CollectionChecklist, {
    groups: ["Films"],
    collections: [
      { id: 1, title: "Alien", group: "Films" },
      { id: 2, title: "Saga", group: "Films" },
    ],
    onchange,
  });
  expect(screen.getByRole("checkbox", { name: "Films" })).not.toBeChecked();
  await fireEvent.input(screen.getByLabelText("Filter collections"), {
    target: { value: "sag" },
  });
  expect(screen.queryByLabelText("Alien")).toBeNull();
  await fireEvent.click(screen.getByLabelText("Saga"));
  expect(onchange).toHaveBeenCalledWith({ all: false, groups: [], ids: [2] });
});
