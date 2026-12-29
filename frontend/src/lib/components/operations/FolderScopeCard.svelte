<script lang="ts">
  import type { Snippet } from "svelte";
  import type { FolderRootsResponse } from "../../../generated/rest/types.gen";
  import { keysOf } from "../../utils/records";
  import { sidebarState } from "../../stores/sidebarState.svelte";
  import type { FolderScope } from "../../features/operations/folderScope.svelte";
  import Checklist from "../ui/Checklist.svelte";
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

  const KINDS = { movies: "Movies", shows: "Shows" };
  /** The folders of *roots* told apart by kind, as movies and shows can share one. */
  const foldersOf = (roots: FolderRootsResponse) =>
    keysOf(KINDS).flatMap((kind) =>
      roots[kind].map((folder) => ({
        value: `${kind}:${folder}`,
        label: folder,
        group: KINDS[kind],
      })),
    );
  let options = $derived(foldersOf(scope.folders));
  let chosen = $derived(foldersOf(scope.chosen).map(({ value }) => value));

  function choose(values: string[]) {
    const rootsOf = (kind: keyof typeof KINDS) =>
      scope.folders[kind].filter((folder) => values.includes(`${kind}:${folder}`));
    scope.choose({ movies: rootsOf("movies"), shows: rootsOf("shows") });
  }
</script>

{#snippet folderNotice()}
  <span class="hint">{scope.query.data ? "No media folders found." : "Loading folders..."}</span>
{/snippet}

<DataStatus label="folders" query={scope.query} />
<div class="option-card">
  <div style:opacity={scope.useSidebarItems ? 0.5 : undefined}>
    <Checklist
      label="Folders"
      {options}
      selected={scope.useSidebarItems ? [] : chosen}
      onchange={choose}
      notice={options.length === 0 ? folderNotice : undefined}
    />
  </div>
  {@render collections?.()}
  <SidebarItemsOption
    checked={scope.useSidebarItems}
    sidebarItems={sidebarState.current}
    muted={!scope.useSidebarItems && chosen.length > 0}
    onchange={(checked) => (scope.useSidebarItems = checked)}
  />
</div>
