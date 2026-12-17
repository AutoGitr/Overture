import { fireEvent, screen } from "@testing-library/svelte";
import { beforeEach, expect, it, vi } from "vitest";
import SourcePicker from "../../../../lib/components/collections/SourcePicker.svelte";
import { queryClient } from "../../../../lib/rest/queryClient";
import { mockFetchRoutes } from "../../../helpers/fetch";
import { renderWithQueryClient } from "../../../helpers/render";

beforeEach(() => queryClient.clear());

it("clears the franchise once its field is blank, and not while a name is typed", async () => {
  const onclear = vi.fn();
  renderWithQueryClient(SourcePicker, {
    kind: "franchise",
    label: "Saga",
    id: 10,
    onpick: vi.fn(),
    onclear,
  });
  const field = screen.getByLabelText("Saga TMDB franchise ID");
  await fireEvent.input(field, { target: { value: "Star" } });
  expect(onclear).not.toHaveBeenCalled();
  await fireEvent.keyDown(field, { key: "a" });
  await fireEvent.input(field, { target: { value: "" } });
  expect(onclear).toHaveBeenCalledOnce();
});

it("says when a search finds nothing, or fails", async () => {
  let answer = () => Response.json({ results: [] });
  mockFetchRoutes({ "/api/tmdb/people/search": () => answer() });
  renderWithQueryClient(SourcePicker, { kind: "person", label: "Cast", onpick: vi.fn() });
  const field = screen.getByLabelText("Cast TMDB person ID");
  await fireEvent.input(field, { target: { value: "Nobody" } });
  await fireEvent.keyDown(field, { key: "Enter" });
  expect(await screen.findByText("No matches.")).toBeInTheDocument();

  answer = () => Response.json({ detail: "TMDB is away" }, { status: 400 });
  await fireEvent.input(field, { target: { value: "Someone" } });
  await fireEvent.keyDown(field, { key: "Enter" });
  expect(await screen.findByRole("alert")).toHaveTextContent("TMDB is away");
});
