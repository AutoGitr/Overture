<script lang="ts">
  import type { Snippet } from "svelte";
  import { sidebarState } from "../../stores/sidebarState.svelte";
  import type { FolderScope } from "../../features/operations/folderScope.svelte";
  import Checklist, { type ChecklistGroup } from "../ui/Checklist.svelte";
  import DataStatus from "../ui/DataStatus.svelte";
  import SidebarItemsOption from "./SidebarItemsOption.svelte";

  let {
    scope,
    collections,
  }: {
    scope: FolderScope;
    /** What the run checks of collections, shown between the folders and the sidebar choice. */
    collections?: Snippet;
  } = $props();

  let movieFolders = $derived(scope.useSidebarItems ? [] : scope.movieFolders);
  let showFolders = $derived(scope.useSidebarItems ? [] : scope.showFolders);
  let movieFolderSet = $derived<ReadonlySet<string>>(new Set(movieFolders));
  let showFolderSet = $derived<ReadonlySet<string>>(new Set(showFolders));
  let totalFolders = $derived(scope.folders.movies.length + scope.folders.shows.length);
  let groups = $derived<ChecklistGroup[]>([
    {
      key: "movie",
      label: "Movies",
      options: scope.folders.movies.map((folder) => ({
        id: folder,
        label: folder,
        checked: movieFolderSet.has(folder),
      })),
    },
    {
      key: "show",
      label: "Shows",
      options: scope.folders.shows.map((folder) => ({
        id: folder,
        label: folder,
        checked: showFolderSet.has(folder),
      })),
    },
  ]);
  let allSelected = $derived(
    totalFolders > 0 &&
      movieFolders.length === scope.folders.movies.length &&
      showFolders.length === scope.folders.shows.length,
  );
</script>

{#snippet folderNotice()}
  <span class="hint">{scope.query.data ? "No media folders found." : "Loading folders..."}</span>
{/snippet}

<DataStatus
  label="folders"
  error={scope.query.error}
  loading={scope.query.isFetching}
  hasData={scope.query.data !== undefined}
  onretry={async () => scope.query.refetch()}
/>
<div class="option-card">
  <div style:opacity={scope.useSidebarItems ? 0.5 : undefined}>
    <Checklist
      label="Folders"
      {groups}
      {allSelected}
      selectAllDisabled={totalFolders === 0}
      notice={totalFolders === 0 ? folderNotice : undefined}
      ontoggle={(groupKey, folder) => scope.toggle(folder, groupKey === "show" ? "show" : "movie")}
      ontoggleall={(checked) => scope.toggleAll(checked)}
    />
  </div>
  {@render collections?.()}
  <SidebarItemsOption
    checked={scope.useSidebarItems}
    sidebarItems={sidebarState.current}
    muted={!scope.useSidebarItems && scope.movieFolders.length + scope.showFolders.length > 0}
    onchange={(checked) => (scope.useSidebarItems = checked)}
  />
</div>
