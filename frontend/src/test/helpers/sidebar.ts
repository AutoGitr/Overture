import { sidebarState, type SidebarListed } from "../../lib/stores/sidebarState.svelte";

/** Make the sidebar list *shown*, keeping the rest of what it lists. */
export function showInSidebar(shown: Partial<SidebarListed>): void {
  sidebarState.listed = {
    view: "",
    current: null,
    listedCollections: null,
    records: [],
    ...sidebarState.listed,
    ...shown,
  };
}
