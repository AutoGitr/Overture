import { fireEvent, screen } from "@testing-library/svelte";
import { beforeEach, describe, expect, it } from "vitest";
import FolderScopeCard from "../../../../lib/components/operations/FolderScopeCard.svelte";
import { createFolderScope } from "../../../../lib/features/operations/folderScope.svelte";
import { queryClient } from "../../../../lib/rest/queryClient";
import { mockFetchRoutes } from "../../../helpers/fetch";
import { construct, renderWithQueryClient } from "../../../helpers/render";
import { showInSidebar } from "../../../helpers/sidebar";

const folder = (name: string) => screen.getByRole("checkbox", { name });

describe("FolderScopeCard", () => {
  beforeEach(() => {
    queryClient.clear();
    localStorage.clear();
  });

  it("chooses movie and show folders, all of them, or the sidebar's items instead", async () => {
    mockFetchRoutes({ "/api/library/folder-roots": { movies: ["/movies"], shows: ["/shows"] } });
    showInSidebar({ current: { type: "movie", itemIds: [7] } });
    const scope = construct(() => createFolderScope("audit", () => true));
    renderWithQueryClient(FolderScopeCard, { scope });
    await screen.findByRole("checkbox", { name: "/shows" });
    if (scope.showFolders.length > 0) await fireEvent.click(folder("Deselect all folders"));
    expect(folder("/shows")).not.toBeChecked();

    await fireEvent.click(folder("/shows"));
    expect([...scope.showFolders]).toEqual(["/shows"]);
    await fireEvent.click(folder("Select all folders"));
    expect([...scope.movieFolders]).toEqual(["/movies"]);

    await fireEvent.click(folder("Current sidebar items 1 movie"));
    expect(scope.useSidebarItems).toBe(true);
    expect(folder("/movies")).not.toBeChecked();
    expect(folder("/shows")).not.toBeChecked();
  });
});
