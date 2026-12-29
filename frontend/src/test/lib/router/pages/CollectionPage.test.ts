import { fireEvent, screen, waitFor } from "@testing-library/svelte";
import { beforeEach, describe, expect, it } from "vitest";
import {
  getCollectionOptions,
  listCollectionsOptions,
} from "../../../../generated/rest/@tanstack/svelte-query.gen";
import { queryClient } from "../../../../lib/rest/queryClient";
import CollectionPage from "../../../../lib/router/pages/CollectionPage.svelte";
import { navigate } from "../../../../lib/router/routes";
import { uiState } from "../../../../lib/stores/uiState.svelte";
import { mockFetchRoutes, mockOutage } from "../../../helpers/fetch";
import {
  collection as collectionRow,
  collectionDetail as collection,
} from "../../../helpers/fixtures";
import { renderWithQueryClient, retryEach } from "../../../helpers/render";

const action = collection({ id: 12, title: "Action" });

async function openCollection(collectionSlug: string) {
  await navigate("/collections/:collectionSlug", { params: { collectionSlug } });
}

describe("CollectionPage", () => {
  beforeEach(() => {
    queryClient.clear();
    uiState.mobileShowDetail = false;
  });

  it("selects the collection its URL names once its detail has loaded", async () => {
    mockFetchRoutes({
      "/api/collections/defaults": {},
      "/api/collection-groups": [],
      "/api/library/libraries": [],
      "/api/library/items": { items: [] },
      "/api/collections/12": action,
    });
    await openCollection("12-action");

    renderWithQueryClient(CollectionPage);

    expect(await screen.findByRole("heading", { name: "Action" })).toBeInTheDocument();
    expect(uiState.mobileShowDetail).toBe(true);
  });

  it("links a set's collection to its group's page", async () => {
    mockFetchRoutes({
      "/api/collections/defaults": {},
      "/api/collection-groups": [],
      "/api/library/libraries": [],
      "/api/library/items": { items: [] },
      "/api/collections/12": collection({
        id: 12,
        title: "1990s",
        collection_group: "Decades",
        generated_value: "1990",
      }),
    });
    await openCollection("12-1990s");

    renderWithQueryClient(CollectionPage);

    expect(await screen.findByRole("link", { name: "Set: Decades" })).toHaveAttribute(
      "href",
      "/collections/groups/Decades",
    );
  });

  it("shows a cached sidebar collection and its images before its detail finishes loading", async () => {
    const { promise: detail, resolve: resolveDetail } = Promise.withResolvers<Response>();
    queryClient.setQueryData(listCollectionsOptions().queryKey, [
      collectionRow({
        id: 12,
        title: "Action",
        server_poster_version: "p1",
        server_background_version: "b1",
      }),
    ]);
    mockFetchRoutes({
      "/api/collections/defaults": {},
      "/api/collection-groups": [],
      "/api/library/libraries": [],
      "/api/library/items": { items: [] },
      "/api/collections/12/art/poster/sources": { sources: {} },
      "/api/collections/12": async () => detail,
    });
    await openCollection("12-action");

    const { container } = renderWithQueryClient(CollectionPage);

    expect(screen.getByRole("heading", { name: "Action" })).toBeInTheDocument();
    expect(
      container.querySelector('img[src="/api/collections/12/image/poster?t=p1&size=display"]'),
    ).not.toBeNull();
    expect(
      container.querySelector('img[src="/api/collections/12/image/background?t=b1&size=display"]'),
    ).not.toBeNull();

    resolveDetail(Response.json(action));
    expect(await screen.findByRole("heading", { name: "Action" })).toBeInTheDocument();
  });

  it("selects nothing for a collection the server no longer lists", async () => {
    const { fetchMock } = mockFetchRoutes({
      "/api/collections/defaults": {},
      "/api/collection-groups": [],
      "/api/library/libraries": [],
      "/api/library/items": { items: [] },
      "/api/collections/12": () =>
        Response.json({ detail: "Collection not found" }, { status: 404 }),
    });
    await openCollection("12-action");

    renderWithQueryClient(CollectionPage);

    expect(await screen.findByText("Select a collection from the sidebar")).toBeInTheDocument();
    expect(await screen.findByRole("alert")).toHaveTextContent("Collection not found");
    expect(fetchMock).toHaveBeenCalled();
  });

  it("shows no collection on the collections list", async () => {
    mockFetchRoutes({
      "/api/collections/defaults": {},
      "/api/collection-groups": [],
    });
    uiState.mobileShowDetail = true;
    await navigate("/collections");

    const { container } = renderWithQueryClient(CollectionPage);

    expect(await screen.findByText("Select a collection from the sidebar")).toBeInTheDocument();
    expect(container.querySelector(".detail-empty")).not.toBeNull();
    expect(uiState.mobileShowDetail).toBe(false);
  });

  it("waits for a failed detail to be retried before deciding what is selected", async () => {
    let available = false;
    mockFetchRoutes({
      "/api/collections/defaults": {},
      "/api/collection-groups": [],
      "/api/library/libraries": [],
      "/api/library/items": { items: [] },
      "/api/collections/12": () =>
        available
          ? Response.json(action)
          : Response.json({ detail: "Collections unavailable" }, { status: 404 }),
    });
    await openCollection("12-action");
    renderWithQueryClient(CollectionPage);

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "collection: Collections unavailable Data is unavailable.",
    );
    expect(screen.queryByRole("heading", { name: "Action" })).not.toBeInTheDocument();

    available = true;
    await fireEvent.click(screen.getByRole("button", { name: "Retry collection" }));

    expect(await screen.findByRole("heading", { name: "Action" })).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("offers to read again each thing a new collection's form is missing", async () => {
    const outage = mockOutage({
      "/api/collections/defaults": {},
      "/api/collection-groups": [],
      "/api/library/libraries": [],
      "/api/tmdb/collections/10": { tmdb_id: 10, title: "Alien Collection", items: [] },
    });
    await navigate("/collections/new", { search: { tmdb_id: 10 } });
    renderWithQueryClient(CollectionPage);
    await screen.findByRole("button", { name: "Retry TMDB collection" });

    outage.restore();
    await retryEach("libraries", "TMDB collection", "collection groups");

    await waitFor(() => expect(screen.getByDisplayValue("Alien Collection")).toBeInTheDocument());
  });

  it("offers to read again each thing a saved collection's form is missing", async () => {
    const outage = mockOutage({
      "/api/collection-groups": [],
      "/api/library/libraries": [],
      "/api/library/items": { items: [] },
    });
    queryClient.setQueryData(
      getCollectionOptions({ path: { collection_id: 12 } }).queryKey,
      action,
    );
    await openCollection("12-action");
    renderWithQueryClient(CollectionPage);
    expect(await screen.findAllByRole("button", { name: "Retry library items" })).toHaveLength(2);

    outage.restore();
    await retryEach("libraries", "library items", "collection groups");
  });
});
