<script lang="ts" module>
  import type { CollectionDraft as Draft } from "../../features/collections/collectionDraft.svelte";
  import type { CollectionEditor as Editor } from "../../features/collections/collectionEditor.svelte";
  import type { CollectionGroupEditor as GroupEditor } from "../../features/collections/collectionGroupEditor.svelte";

  /** What a configure form edits: a collection, a new collection or set, or a group. */
  export type ConfigureEditor = Editor | Draft | GroupEditor;
</script>

<script lang="ts">
  import { inPlace } from "../../utils/draft.svelte";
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
    collection?: CollectionDetail | null;
    editor: ConfigureEditor;
    libraryItems?: MediaItemSummary[];
    groups?: string[];
    formId: string;
    libraries: LibrarySectionRead[];
  } = $props();

  let noun = $derived(editor instanceof CollectionGroupEditor ? "Group" : "Collection");
  /** One collection, or what a group page and a new set edit alike: a group's defaults and its set. */
  let target = $derived.by(() => {
    if (editor instanceof CollectionGroupEditor) {
      return { group: true, form: editor.form, name: editor.name } as const;
    }
    if (editor instanceof CollectionDraft && editor.kind === "set") {
      return { group: true, form: editor.set, name: editor.setGroup } as const;
    }
    return { group: false, editor } as const;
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
      {#if editor instanceof CollectionGroupEditor}
        <PresetUseNotice
          subject={{ group: editor.name }}
          onreviewed={async () => editor.reload()}
        />
      {:else if editor instanceof CollectionEditor}
        <PresetUseNotice
          subject={{ collection_id: editor.collectionId }}
          onreviewed={async () => editor.reload()}
        />
      {/if}
      {#if editor instanceof CollectionGroupEditor}
        <CollectionGroupDefinition {editor} {libraries} />
      {:else}
        <CollectionDefinition {editor} {groups} {libraries} />
      {/if}
    </section>

    {#if target.group && target.form.generator}
      {const form = $derived(target.form)}
      {const generator = $derived(target.form.generator)}
      <section id="{formId}-content" aria-label="{noun} content" tabindex="-1">
        <DetailForm
          collapsible
          title="Content"
          description="What the set makes a collection for, and what every one needs."
          busy={editor.busy}
          disabled={form.libraryIds.length === 0}
        >
          <CollectionSetEditor
            generator={inPlace(() => generator)}
            libraryIds={form.libraryIds}
            {libraries}
            capabilities={form.capabilities}
            capabilitiesFor={(mediaType) => form.options.for(mediaType).data}
            mediaTypes={form.mediaTypes}
            group={target.name}
            minimum={form.current.minimum_items ?? null}
            onkindchange={(smart) => form.switchKind(smart)}
          />
          {#if editor instanceof CollectionGroupEditor}
            <div class="actions-row">
              <button
                type="button"
                class="btn btn-secondary"
                disabled={editor.busy}
                onclick={async () => editor.stopSet()}>Stop the set...</button
              >
            </div>
          {/if}
        </DetailForm>
      </section>
    {:else if !target.group}
      <section id="{formId}-content" aria-label="{noun} content" tabindex="-1">
        <CollectionRulePanel editor={target.editor} {libraries} />
      </section>
    {/if}

    {#if editor instanceof CollectionGroupEditor}
      <section id="{formId}-members" aria-label="{noun} members" tabindex="-1">
        <CollectionGroupMembers
          members={editor.members}
          set={!!editor.form.generator}
          candidates={editor.candidates}
          busy={editor.busy}
          onadd={async (ids) => editor.addMembers(ids)}
        />
      </section>
    {:else if collection && editor instanceof CollectionEditor}
      <section id="{formId}-members" aria-label="{noun} members" tabindex="-1">
        <CollectionMembers {editor} {libraryItems} {libraries} />
        {#if collection.lists_missing}<CollectionMissing {collection} />{/if}
      </section>
    {/if}

    <section id="{formId}-settings" aria-label="{noun} settings" tabindex="-1">
      {#if target.group}
        {const form = $derived(target.form)}
        <DetailForm
          collapsible
          title="Settings"
          description="The group's defaults, which each of its collections inherits unless it sets its own."
          busy={editor.busy}
        >
          <CollectionPolicyFields
            policy={form}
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
      {:else}
        <CollectionSettings editor={target.editor} />
      {/if}
    </section>

    <section id="{formId}-schedule" aria-label="{noun} schedule" tabindex="-1">
      {#if target.group}
        <DetailForm
          collapsible
          title="Active dates"
          description="When the group's collections are on the server each year."
          busy={editor.busy}
        >
          <CollectionScheduleFields
            policy={target.form}
            level="group"
            defaults={target.form.defaults.data}
          />
        </DetailForm>
      {:else}
        <CollectionSchedule editor={target.editor} />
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
