import { screen } from "@testing-library/svelte";
import { expect, it } from "vitest";
import CatalogPage from "../../../../lib/router/pages/CatalogPage.svelte";
import { uiState } from "../../../../lib/stores/uiState.svelte";
import { renderWithQueryClient } from "../../../helpers/render";

it("shows the sidebar on a phone, as no entry is open", () => {
  uiState.mobileShowDetail = true;

  renderWithQueryClient(CatalogPage);

  expect(uiState.mobileShowDetail).toBe(false);
  expect(screen.getByText(/^Select a/)).toBeInTheDocument();
});
