import { fireEvent, screen } from "@testing-library/svelte";
import { beforeEach, describe, expect, it, vi } from "vitest";
import SidebarTabs from "../../../../lib/components/sidebar/SidebarTabs.svelte";
import { goToCollection, navigate, route } from "../../../../lib/router/routes";
import { settingsState } from "../../../../lib/stores/settingsState.svelte";
import { uiState } from "../../../../lib/stores/uiState.svelte";
import { appSettings, mediaServers } from "../../../helpers/fixtures";
import { renderWithQueryClient } from "../../../helpers/render";

describe("sidebar tabs", () => {
  beforeEach(async () => {
    settingsState.load(appSettings());
    uiState.setCollectionListing("groups");
    localStorage.clear();
    await navigate("/movies");
  });

  it("offers collections only where the media server supports them", () => {
    settingsState.load(appSettings({ collections_supported: false }));
    renderWithQueryClient(SidebarTabs, { totalMovies: 1, totalShows: 2, totalCollections: 0 });

    expect(screen.queryByRole("button", { name: /^(Collections|Groups)/ })).toBeNull();
  });

  it("opens the last view of the collections, then switches between groups and collections", async () => {
    settingsState.load(
      appSettings({ media_servers: mediaServers("jellyfin"), collections_supported: true }),
    );
    renderWithQueryClient(SidebarTabs, { totalMovies: 1, totalShows: 1, totalCollections: 3 });

    await fireEvent.click(screen.getByRole("button", { name: "Groups (3)" }));
    await vi.waitFor(() => expect(route.pathname).toBe("/collections"));
    expect(uiState.collectionListing).toBe("groups");
    const toggle = screen.getByRole("button", { name: "Groups (3): show collections" });
    expect(toggle).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("button", { name: /^Movies/ })).toHaveAttribute(
      "aria-pressed",
      "false",
    );

    goToCollection({ id: 12, title: "Star Wars" });
    await vi.waitFor(() => expect(route.pathname).toBe("/collections/12-star-wars"));
    await fireEvent.click(toggle);

    expect(route.pathname).toBe("/collections/12-star-wars");
    expect(uiState.collectionListing).toBe("collections");
    expect(localStorage.getItem("overture_collection_view")).toBe('"collections"');
    await fireEvent.click(screen.getByRole("button", { name: "Collections (3): show groups" }));
    expect(uiState.collectionListing).toBe("groups");

    await fireEvent.click(screen.getByRole("button", { name: /^Movies/ }));
    await vi.waitFor(() => expect(route.pathname).toBe("/movies"));
    await fireEvent.click(screen.getByRole("button", { name: "Groups (3)" }));
    await vi.waitFor(() => expect(route.pathname).toBe("/collections"));
    expect(uiState.collectionListing).toBe("groups");
  });

  it("opens the catalog's collections from either tab, keeping the mobile sidebar visible", async () => {
    await navigate("/overturedb/movies");
    renderWithQueryClient(SidebarTabs, { totalMovies: 1, totalShows: 2, totalCollections: 0 });

    await fireEvent.click(screen.getByRole("button", { name: "Collections (0)" }));
    await vi.waitFor(() => expect(route.pathname).toBe("/overturedb/collections"));
    // The catalog's collections have no groups to switch to.
    await fireEvent.click(screen.getByRole("button", { name: "Collections (0)" }));
    expect(route.pathname).toBe("/overturedb/collections");
    await fireEvent.click(screen.getByRole("button", { name: /^Movies/ }));
    await vi.waitFor(() => expect(route.pathname).toBe("/overturedb/movies"));

    uiState.mobileShowDetail = true;
    await fireEvent.click(screen.getByRole("button", { name: "Shows (2)" }));
    await vi.waitFor(() => expect(route.pathname).toBe("/overturedb/shows"));
    expect(uiState.mobileShowDetail).toBe(false);
    await fireEvent.click(screen.getByRole("button", { name: "Collections (0)" }));
    await vi.waitFor(() => expect(route.pathname).toBe("/overturedb/collections"));
  });

  it("keeps what is typed while the collections page loads", async () => {
    settingsState.load(appSettings({ collections_supported: true }));
    renderWithQueryClient(SidebarTabs, { totalMovies: 1, totalShows: 1, totalCollections: 1 });

    await fireEvent.click(screen.getByRole("button", { name: "Groups (1)" }));
    uiState.searchQuery = "Star Wars";
    await vi.waitFor(() => expect(route.pathname).toBe("/collections"));
    uiState.followSection();

    expect(uiState.searchQuery).toBe("Star Wars");
  });

  it("renders the label above the summary icon and count", () => {
    settingsState.load(appSettings({ collections_supported: true }));
    renderWithQueryClient(SidebarTabs, { totalMovies: 5, totalShows: 3, totalCollections: 2 });

    const movieButton = screen.getByRole("button", { name: "Movies (5)" });
    const label = movieButton.querySelector(".label");
    const summary = movieButton.querySelector(".summary");
    expect(label).not.toBeNull();
    expect(summary).not.toBeNull();
    expect(label!.compareDocumentPosition(summary!)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
  });
});
