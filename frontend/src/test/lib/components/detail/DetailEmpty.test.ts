import { render } from "@testing-library/svelte";
import { expect, it } from "vitest";
import DetailEmpty from "../../../../lib/components/detail/DetailEmpty.svelte";
import { navigate } from "../../../../lib/router/routes";

it("names movies, shows or collections in the empty state for the open sidebar section", async () => {
  await navigate("/movies", { replace: true });
  const { container } = render(DetailEmpty);
  expect(container.querySelector(".detail-empty")).toHaveTextContent(
    "Select a movie from the sidebar",
  );

  await navigate("/shows", { replace: true });
  expect(container.querySelector(".detail-empty")).toHaveTextContent(
    "Select a show from the sidebar",
  );

  await navigate("/overturedb/collections", { replace: true });
  expect(container.querySelector(".detail-empty")).toHaveTextContent(
    "Select a collection from the sidebar",
  );
});
