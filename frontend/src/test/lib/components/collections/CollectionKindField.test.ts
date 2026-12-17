import { render, screen } from "@testing-library/svelte";
import { expect, it } from "vitest";
import CollectionKindField from "../../../../lib/components/collections/CollectionKindField.svelte";

it("says which servers keep a smart collection regular when several kinds hold it", () => {
  render(CollectionKindField, { smart: true, mixedServers: true });
  expect(screen.getByText(/Jellyfin and Emby have no smart collections/)).toBeInTheDocument();
});
