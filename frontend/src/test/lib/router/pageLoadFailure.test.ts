import { fireEvent, screen } from "@testing-library/svelte";
import { expect, it, vi } from "vitest";
import { navigate } from "../../../lib/router/routes";

vi.mock("../../../lib/router/pages/RedirectToLibrary.svelte", () => {
  throw new TypeError("Failed to fetch dynamically imported module");
});

it("says so when a page's code cannot be loaded, offering to reload", async () => {
  await navigate("/unknown" as "/movies").catch(() => {});
  expect(await screen.findByText("Could not open this page")).toBeInTheDocument();
  const reload = vi.fn<() => void>();
  vi.stubGlobal("location", { reload });

  await fireEvent.click(screen.getByRole("button", { name: "Reload" }));

  expect(reload).toHaveBeenCalledOnce();
});
