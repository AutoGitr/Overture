<script lang="ts" module>
  import type { CollectionDraft as Draft } from "../../features/collections/collectionDraft.svelte";
  import type { CollectionEditor as Editor } from "../../features/collections/collectionEditor.svelte";
  import type { CollectionGroupEditor as GroupEditor } from "../../features/collections/collectionGroupEditor.svelte";

  /** What a configure form edits: a collection, a new collection or set, or a group. */
  export type ConfigureEditor = Editor | Draft | GroupEditor;
</script>

<script lang="ts">
  import type {
    CollectionDetail,
    MediaItemSummary,
    LibrarySectionRead,
  } from "../../../generated/rest/types.gen";
  import { route } from "../../router/routes";
  import { revealSection } from "../../utils/collections/revealSection";
  import { CollectionDraft } from "../../features/collections/collectionDraft.svelte";
  import { CollectionEditor } from "../../features/collections/collectionEditor.svelte";
  import { CollectionGroupEditor } from "../../features/collections/collectionGroupEditor.svelte";
  import { settingsState } from "../../stores/settingsState.svelte";
  import CollectionDefinition from "./CollectionDefinition.svelte";
  import CollectionGroupDefinition from "./CollectionGroupDefinition.svelte";
  import CollectionGroupMembers from "./CollectionGroupMembers.svelte";
  import CollectionRulePanel from "./CollectionRulePanel.svelte";
  import CollectionSettings from "./CollectionSettings.svelte";
  import CollectionMissing from "./CollectionMissing.svelte";
  import CollectionPolicyFields from "./CollectionPolicyFields.svelte";
  import CollectionScheduleFields from "./CollectionScheduleFields.svelte";
  import CollectionSchedule from "./CollectionSchedule.svelte";
  import CollectionSetEditor from "./CollectionSetEditor.svelte";
  import CollectionMembers from "./CollectionMembers.svelte";
  import DetailForm from "../detail/DetailForm.svelte";
  import FieldRow from "../ui/FieldRow.svelte";
  import WorkflowSections from "./WorkflowSections.svelte";
  import PresetUseNotice from "./PresetUseNotice.svelte";
  import DataStatus from "../ui/DataStatus.svelte";

  let {
    collection,
    editor,
    libraryItems = [],
    groups = [],
    formId,
    libraries,
  }: {
    collection?: CollectionDetail;
    editor: ConfigureEditor;
    libraryItems?: MediaItemSummary[];
    groups?: string[];
    formId: string;
    libraries: LibrarySectionRead[];
  } = $props();

  let groupEditor = $derived(editor instanceof CollectionGroupEditor ? editor : null);
  /** A collection, saved or new. */
  let collectionEditor = $derived(editor instanceof CollectionGroupEditor ? null : editor);
  let draft = $derived(editor instanceof CollectionDraft ? editor : null);
  let noun = $derived(groupEditor ? "Group" : "Collection");
  /** What a group page and a new set edit alike: a group's defaults, and its set. */
  let group = $derived.by(() => {
    if (groupEditor) return { form: groupEditor.form, name: groupEditor.name };
    if (draft?.kind === "set") return { form: draft.set, name: draft.setGroup };
    return null;
  });

  // A section link may open this view, so show the section it names once it renders.
  $effect(() => {
    if (route.hash.startsWith(`#${formId}-`)) void revealSection(route.hash.slice(1));
  });
</script>

<WorkflowSections>
  <DataStatus
    label="collection defaults"
    error={editor.defaults.error}
    loading={editor.defaults.isFetching}
    hasData={editor.defaults.data !== undefined}
    onretry={async () => editor.defaults.refetch()}
  />
  <DataStatus
    label="collection options"
    error={editor.capabilities.error}
    loading={editor.capabilities.isFetching}
    hasData={editor.capabilities.data !== undefined}
    onretry={async () => editor.capabilities.refetch()}
  />
  <form
    id={formId}
    aria-label="Configure {noun.toLowerCase()}"
    onsubmit={(event) => {
      event.preventDefault();
      // Enter submits with the first button, Save; the page's footer holds both.
      if (editor.blocker) return;
      void editor.save(
        event.submitter instanceof HTMLButtonElement && event.submitter.value === "sync",
      );
    }}
  >
    <section class="setup" id="{formId}-setup" aria-label="{noun} setup" tabindex="-1">
      {#if groupEditor}
        <PresetUseNotice
          subject={{ group: groupEditor.name }}
          onreviewed={async () => groupEditor.reload()}
        />
      {:else if collectionEditor instanceof CollectionEditor}
        <PresetUseNotice
          subject={{ collection_id: collectionEditor.collectionId }}
          onreviewed={async () => collectionEditor.reload()}
        />
      {/if}
      {#if groupEditor}
        <CollectionGroupDefinition editor={groupEditor} {libraries} />
      {:else if collectionEditor}
        <CollectionDefinition editor={collectionEditor} {groups} {libraries} />
      {/if}
    </section>

    {#if group?.form.current.generator}
      {const form = $derived(group.form)}
      {const generator = $derived(group.form.current.generator)}
      <section id="{formId}-content" aria-label="{noun} content" tabindex="-1">
        <DetailForm
          collapsible
          title="Content"
          description="What the set makes a collection for, and what every one needs."
          busy={editor.busy}
          disabled={form.libraryIds.length === 0}
        >
          <CollectionSetEditor
            bind:generator={() => generator, (value) => (form.current.generator = value)}
            libraryIds={form.libraryIds}
            {libraries}
            capabilities={form.capabilities}
            capabilitiesFor={(mediaType) => form.options.for(mediaType).data}
            mediaTypes={form.mediaTypes}
            group={group.name}
            minimum={form.current.minimum_items ?? null}
            onkindchange={(smart) => form.switchKind(smart)}
          />
          {#if groupEditor}
            <div class="actions-row">
              <button
                type="button"
                class="btn btn-secondary"
                disabled={groupEditor.busy}
                onclick={async () => groupEditor.stopSet()}>Stop the set...</button
              >
            </div>
          {/if}
        </DetailForm>
      </section>
    {:else if !group && collectionEditor}
      <section id="{formId}-content" aria-label="{noun} content" tabindex="-1">
        <CollectionRulePanel editor={collectionEditor} {libraries} />
      </section>
    {/if}

    {#if groupEditor}
      <section id="{formId}-members" aria-label="{noun} members" tabindex="-1">
        <CollectionGroupMembers
          members={groupEditor.members}
          set={!!groupEditor.form.generator}
          candidates={groupEditor.candidates}
          busy={groupEditor.busy}
          onadd={async (ids) => groupEditor.addMembers(ids)}
        />
      </section>
    {:else if collection && collectionEditor instanceof CollectionEditor}
      <section id="{formId}-members" aria-label="{noun} members" tabindex="-1">
        <CollectionMembers editor={collectionEditor} {libraryItems} {libraries} />
        {#if collection.lists_missing}<CollectionMissing {collection} />{/if}
      </section>
    {/if}

    <section id="{formId}-settings" aria-label="{noun} settings" tabindex="-1">
      {#if group}
        {const form = $derived(group.form)}
        <DetailForm
          collapsible
          title="Settings"
          description="The group's defaults, which each of its collections inherits unless it sets its own."
          busy={editor.busy}
        >
          <CollectionPolicyFields
            bind:policy={form.current}
            level="group"
            defaults={form.defaults.data}
            plex={form.capabilities?.visibility ?? false}
            orders={form.orders}
            arr={form.arr}
            memberLabels={form.capabilities?.member_labels ?? false}
            filtering={!!form.generator?.smart}
          />
          <!-- Only Plex keeps empty collections, which a separator is. -->
          {#if settingsState.hasServerType("plex")}
            <FieldRow
              label="Separator"
              hint="An empty collection titled after the group, with generated art, right before the group's collections. Turning it on sets the Sort title to {'{group} {title}'} when the group's sort titles do not start with its name, since a collection sorting by its own name, as Plex's letter bar does, leaves nothing to head."
            >
              <input type="checkbox" aria-label="Separator" bind:checked={form.current.separator} />
            </FieldRow>
          {/if}
        </DetailForm>
      {:else if collectionEditor}
        <CollectionSettings editor={collectionEditor} />
      {/if}
    </section>

    <section id="{formId}-schedule" aria-label="{noun} schedule" tabindex="-1">
      {#if group}
        <DetailForm
          collapsible
          title="Active dates"
          description="When the group's collections are on the server each year."
          busy={editor.busy}
        >
          <CollectionScheduleFields
            bind:policy={group.form.current}
            level="group"
            defaults={group.form.defaults.data}
          />
        </DetailForm>
      {:else if collectionEditor}
        <CollectionSchedule editor={collectionEditor} />
      {/if}
    </section>
  </form>
</WorkflowSections>

<style>
  form {
    display: flex;
    flex-direction: column;
    gap: var(--space-4);
  }
  section {
    scroll-margin-block: var(--space-4);
  }
  .setup {
    display: flex;
    flex-direction: column;
    gap: var(--space-3);
  }
</style>
