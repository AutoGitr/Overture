<script lang="ts">
  import Download from "@lucide/svelte/icons/download";
  import Folder from "@lucide/svelte/icons/folder";
  import Settings from "@lucide/svelte/icons/settings";
  import Trash from "@lucide/svelte/icons/trash";
  import { createQuery } from "@tanstack/svelte-query";
  import { getPresetIssueOptions } from "../../../generated/rest/@tanstack/svelte-query.gen";
  import type { LibrarySectionRead } from "../../../generated/rest/types.gen";
  import { goToGroup } from "../../router/routes";
  import { configureSections, setSectionView } from "../../stores/sectionState.svelte";
  import { CollectionGroupEditor } from "../../features/collections/collectionGroupEditor.svelte";
  import { countOf } from "../../utils/plural";
  import CollectionConfigure from "./CollectionConfigure.svelte";
  import CollectionSaveBar from "./CollectionSaveBar.svelte";
  import ConfigureNavigation, { type ConfigureSection } from "./ConfigureNavigation.svelte";
  import ContributeIssueLink from "../detail/ContributeIssueLink.svelte";
  import DataStatus from "../ui/DataStatus.svelte";
  import DetailPanelBase from "../detail/DetailPanelBase.svelte";
  import StatusTab from "../ui/StatusTab.svelte";

  let {
    group,
    libraries,
  }: {
    group: string;
    libraries: LibrarySectionRead[];
  } = $props();
  setSectionView(configureSections());

  const editor = new CollectionGroupEditor(
    () => group,
    () => libraries,
  );
  const presetIssue = createQuery(() => getPresetIssueOptions({ query: { group } }));
  const panelId = $props.id();
  const formId = `${panelId}-configure`;
  let set = $derived(editor.form.generator);
  let dimension = $derived(
    set
      ? (editor.form.dimensions.find((entry) => entry.dimension === set.dimension)?.label ??
          set.dimension)
      : null,
  );
  let sections = $derived<ConfigureSection[]>(
    set
      ? ["setup", "content", "members", "settings", "schedule"]
      : ["setup", "members", "settings", "schedule"],
  );
</script>

<DetailPanelBase
  emptyMessage="Select a group from the sidebar"
  isEmpty={false}
  subjectKey="collection-group:{group}"
  title={group}
  posterUrl={null}
  showPoster={false}
  tabs={configure}
  footer={editor.saved.data ? saveBar : undefined}
>
  {#snippet emptyIcon()}<Folder size={64} />{/snippet}
  {#snippet posterIcon()}<Folder size={48} />{/snippet}
  {#snippet meta()}
    <span>{countOf(editor.members.length, "collection")}</span>
    {#if dimension}<span class="badge badge-accent">Set: {dimension}</span>{/if}
  {/snippet}
  {#snippet badges()}
    <ContributeIssueLink
      issue={presetIssue.data}
      label="Contribute to OvertureDB as a preset on GitHub"
    />
  {/snippet}
  {#snippet recordActions()}
    <button
      type="button"
      class="tab-item"
      title="Export the group, its set and its collections as a file"
      aria-label="Export group"
      disabled={editor.busy}
      onclick={() => void editor.export()}
    >
      <Download size={16} />
    </button>
    <button
      type="button"
      class="tab-item danger"
      title="Delete group"
      aria-label="Delete group"
      disabled={editor.busy}
      onclick={() => void editor.delete()}
    >
      <Trash size={16} />
    </button>
  {/snippet}
  {#snippet sectionLinks()}
    <ConfigureNavigation
      {formId}
      configuring
      {sections}
      onopen={(target) => goToGroup(group, target)}
    />
  {/snippet}
  {#snippet content()}
    <DataStatus
      label="group"
      error={editor.saved.error}
      loading={editor.saved.isFetching}
      hasData={editor.saved.data !== undefined}
      onretry={async () => editor.saved.refetch()}
    />
    {#if editor.saved.data}
      <CollectionConfigure {editor} {formId} {libraries} />
    {/if}
  {/snippet}
</DetailPanelBase>

{#snippet saveBar()}
  <CollectionSaveBar {editor} {formId} />
{/snippet}

{#snippet configure()}
  <StatusTab icon={Settings} label="Configure" active />
{/snippet}
