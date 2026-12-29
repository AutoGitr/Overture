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
  import { getSectionView } from "../../stores/sectionState.svelte";
  import { revealLinked } from "./ConfigureNavigation.svelte";
  import { CollectionDraft } from "../../features/collections/collectionDraft.svelte";
  import { CollectionEditor } from "../../features/collections/collectionEditor.svelte";
  import { CollectionGroupEditor } from "../../features/collections/collectionGroupEditor.svelte";
  import { CollectionGroupForm } from "../../features/collections/collectionGroupForm.svelte";
  import { CollectionRuleForm } from "../../features/collections/collectionFormShared.svelte";
  import { settingsState } from "../../stores/settingsState.svelte";
  import CollectionDefinition from "./CollectionDefinition.svelte";
  import CollectionGroupDefinition from "./CollectionGroupDefinition.svelte";
  import CollectionGroupMembers from "./CollectionGroupMembers.svelte";
  import CollectionRulePanel from "./CollectionRulePanel.svelte";
  import CollectionMissing from "./CollectionMissing.svelte";
  import CollectionPolicyFields from "./CollectionPolicyFields.svelte";
  import CollectionScheduleFields from "./CollectionScheduleFields.svelte";
  import CollectionSetEditor from "./CollectionSetEditor.svelte";
  import CollectionMembers from "./CollectionMembers.svelte";
  import DetailForm from "../detail/DetailForm.svelte";
  import FieldRow from "../ui/FieldRow.svelte";
  import SourcePicker from "./SourcePicker.svelte";
  import WorkflowSections from "./WorkflowSections.svelte";
  import PresetUseNotice from "./PresetUseNotice.svelte";
  import DataStatus from "../ui/DataStatus.svelte";
  import Notice from "../ui/Notice.svelte";
  import { serverStandings } from "../../utils/collections/copyStandings";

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

  const id = $props.id();
  let noun = $derived(editor instanceof CollectionGroupEditor ? "Group" : "Collection");
  /** One collection's rule, or what a group page and a new set edit alike: a group's defaults and its set. */
  let form = $derived.by(() => {
    if (editor instanceof CollectionGroupEditor) return editor.form;
    return editor instanceof CollectionDraft && editor.kind === "set" ? editor.set : editor;
  });
  let group = $derived(form instanceof CollectionGroupForm);
  /** A collection is kept in libraries, so its settings wait until one is chosen. */
  let unplaced = $derived(!group && form.libraryIds.length === 0);

  // A section link may open this view, so show the section it names once it renders.
  const view = getSectionView();
  $effect(() => revealLinked(formId, view));
</script>

<WorkflowSections>
  <DataStatus label="collection defaults" query={form.defaults} />
  <DataStatus label="collection options" query={form.options.for(form.mediaTypes[0] ?? "movie")} />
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
        {#each serverStandings(editor.collection.copies) as standing (standing.serverId)}
          {#if standing.behind}
            <Notice
              tone="warning"
              title="{settingsState.serverTitle(standing.serverId)} is behind"
              message={standing.reason}
            />
          {/if}
        {/each}
      {/if}
      {#if editor instanceof CollectionGroupEditor}
        <CollectionGroupDefinition {editor} {libraries} />
      {:else}
        <CollectionDefinition {editor} {groups} {libraries} />
      {/if}
    </section>

    {#if form instanceof CollectionRuleForm}
      <section id="{formId}-content" aria-label="{noun} content" tabindex="-1">
        <CollectionRulePanel editor={form} {libraries} />
      </section>
    {:else if form.generator && !(editor instanceof CollectionEditor)}
      <section id="{formId}-content" aria-label="{noun} content" tabindex="-1">
        <DetailForm
          title="Content"
          description="What the set makes a collection for, and what every one needs."
          busy={editor.busy}
          disabled={form.libraryIds.length === 0}
        >
          <CollectionSetEditor
            {form}
            name={editor instanceof CollectionDraft ? editor.setGroup : editor.name}
            {libraries}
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
      <DetailForm
        title="Settings"
        description={group
          ? "The group's defaults, which each of its collections inherits unless it sets its own."
          : "Sorting, syncing and how the server shows the collection."}
        busy={editor.busy}
        disabled={unplaced}
      >
        <CollectionPolicyFields
          policy={form}
          level={group ? "group" : "collection"}
          defaults={form.defaults.data}
          plex={form.plex}
          orders={form.orders}
          sortHint={group
            ? undefined
            : form.smart
              ? "Plex sorts smart collections itself."
              : "Custom keeps the order of the first list the criteria use."}
          arr={form.arr}
          smart={form.smart}
        >
          {#if form instanceof CollectionRuleForm}
            {const rule = $derived(form.rule)}
            <FieldRow
              label="Limit"
              for="{id}-limit"
              hint="Keeps the first members of each library in the chosen sort."
            >
              <input
                id="{id}-limit"
                type="number"
                min="1"
                max="10000"
                placeholder="All matches"
                disabled={form.generated}
                value={rule.limit ?? ""}
                oninput={(event) =>
                  (rule.limit = event.currentTarget.value
                    ? event.currentTarget.valueAsNumber
                    : null)}
              />
            </FieldRow>
          {/if}
        </CollectionPolicyFields>
        {#if form instanceof CollectionRuleForm}
          {const ruled = $derived(form)}
          {#if form.mediaTypes.includes("movie")}
            <FieldRow
              label="TMDB collection ID"
              hint="Used for art and themes; Content decides the members."
            >
              <SourcePicker
                kind="franchise"
                label="Collection"
                id={form.tmdbCollectionId}
                onpick={(picked) => (ruled.tmdbCollectionId = picked)}
                onclear={() => (ruled.tmdbCollectionId = null)}
              />
            </FieldRow>
          {/if}
          <!-- Only Plex keeps empty collections, which a separator is. -->
        {:else if settingsState.hasServerType("plex")}
          <FieldRow
            label="Separator"
            hint="An empty collection titled after the group, with generated art, right before the group's collections. Turning it on sets the Sort title to {'{group} {title}'} when the group's sort titles do not start with its name, since a collection sorting by its own name, as Plex's letter bar does, leaves nothing to head."
          >
            <input type="checkbox" aria-label="Separator" bind:checked={form.current.separator} />
          </FieldRow>
        {/if}
      </DetailForm>
    </section>

    <section id="{formId}-schedule" aria-label="{noun} schedule" tabindex="-1">
      <DetailForm
        title="Active dates"
        description={group
          ? "When the group's collections are on the server each year."
          : "When the collection is on the server each year."}
        busy={editor.busy}
        disabled={unplaced}
      >
        <CollectionScheduleFields
          policy={form}
          level={group ? "group" : "collection"}
          defaults={form.defaults.data}
        />
      </DetailForm>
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
