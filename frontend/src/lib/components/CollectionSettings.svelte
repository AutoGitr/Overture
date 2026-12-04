<script lang="ts">
  import type { CollectionDraft } from "../utils/collectionDraft.svelte";
  import type { CollectionEditor } from "../utils/collectionEditor.svelte";
  import { formPolicy } from "../utils/collectionFormShared.svelte";
  import CollectionPolicyFields from "./CollectionPolicyFields.svelte";
  import DetailForm from "./DetailForm.svelte";
  import FieldRow from "./FieldRow.svelte";
  import SourcePicker from "./SourcePicker.svelte";

  let { editor }: { editor: CollectionEditor | CollectionDraft } = $props();

  const identityId = $props.id();
  let capabilities = $derived(editor.capabilities.data);
  let policy = $derived(formPolicy(editor));
</script>

<DetailForm
  collapsible
  title="Settings"
  description="Sorting, syncing and how the server shows the collection."
  busy={editor.busy}
  disabled={editor.libraryIds.length === 0}
>
  <CollectionPolicyFields
    bind:policy
    level="collection"
    defaults={editor.defaults.data}
    plex={capabilities?.visibility ?? false}
    orders={editor.orders}
    sortHint={editor.smart
      ? "Plex sorts smart collections itself."
      : "Custom keeps the order of the first list the criteria use."}
    sync={!editor.smart}
    arr={editor.arr}
    memberLabels={capabilities?.member_labels ?? false}
    filtering={editor.smart}
  >
    <FieldRow
      label="Limit"
      for={`${identityId}-limit`}
      hint="Keeps the first members of each library in the chosen sort."
    >
      <input
        id={`${identityId}-limit`}
        type="number"
        min="1"
        max="10000"
        placeholder="All matches"
        disabled={editor.generated}
        value={editor.rule.limit ?? ""}
        oninput={(event) =>
          (editor.rule.limit = event.currentTarget.value
            ? event.currentTarget.valueAsNumber
            : null)}
      />
    </FieldRow>
  </CollectionPolicyFields>
  {#if editor.mediaTypes.includes("movie")}
    <FieldRow
      label="TMDB collection ID"
      hint="Used for art and themes; Content decides the members."
    >
      <SourcePicker
        kind="franchise"
        label="Collection"
        id={editor.tmdbCollectionId ?? 0}
        onpick={(id) => (editor.tmdbCollectionId = id)}
        onclear={() => (editor.tmdbCollectionId = undefined)}
      />
    </FieldRow>
  {/if}
</DetailForm>
