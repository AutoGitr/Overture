<script lang="ts">
  import { inPlace } from "../../utils/draft.svelte";
  import { createMutation, createQuery, keepPreviousData } from "@tanstack/svelte-query";
  import {
    previewCollectionMutation,
    recommendCollectionKindOptions,
  } from "../../../generated/rest/@tanstack/svelte-query.gen";
  import type { LibrarySectionRead } from "../../../generated/rest/types.gen";
  import { countOf } from "../../utils/plural";
  import type { CollectionDraft } from "../../features/collections/collectionDraft.svelte";
  import type { CollectionEditor } from "../../features/collections/collectionEditor.svelte";
  import { errorMessage } from "../../utils/errors";
  import { inLibraryOrder } from "../../features/libraries.svelte";
  import DetailForm from "../detail/DetailForm.svelte";
  import CollectionKindField from "./CollectionKindField.svelte";
  import LibraryName from "./LibraryName.svelte";
  import Notice from "../ui/Notice.svelte";
  import PendingButton from "../ui/PendingButton.svelte";
  import CriteriaEditor from "./CriteriaEditor.svelte";
  import { settingsState } from "../../stores/settingsState.svelte";

  let {
    editor,
    libraries,
  }: { editor: CollectionEditor | CollectionDraft; libraries: LibrarySectionRead[] } = $props();

  let rule = $derived(editor.rule);

  function libraryName(id: string) {
    const library = libraries.find((each) => each.id === id);
    return library ? settingsState.libraryLabel(library) : id;
  }
  let entries = $derived(inLibraryOrder(libraries, rule.libraries, (entry) => entry.library_id));

  const preview = createMutation(() => previewCollectionMutation());
  /** What the preview is asked for: the criteria as the form holds them now. */
  let request = $derived({
    rule: $state.snapshot(rule),
    // A saved collection never counts as another one holding a title.
    collection_id: editor.collectionId,
  });
  /** The last preview answers the criteria as they are, not as they were before an edit. */
  let previewed = $derived(JSON.stringify(preview.variables?.body) === JSON.stringify(request));

  /** The kind the criteria suit, asked as they are edited where there are smart collections. */
  const recommended = createQuery(() => ({
    ...recommendCollectionKindOptions({ body: { rule: request.rule } }),
    enabled:
      editor.plex &&
      rule.libraries.length > 0 &&
      rule.libraries.every(
        ({ criteria }) => criteria.conditions.length + criteria.groups.length > 0,
      ),
    // An unfinished condition is refused; the last advice stands until it is complete.
    placeholderData: keepPreviousData,
  }));
  /** A kind the criteria need that the collection is not;
   * a generated collection's set decides its kind, so none is suggested for it. */
  let suggested = $derived.by(() => {
    if (editor.generated || !recommended.data) return null;
    return (recommended.data.kind === "smart") === editor.smart ? null : recommended.data;
  });
</script>

<DetailForm
  title="Content"
  description={editor.generated
    ? "Its group's set decides the criteria."
    : editor.smart
      ? "Plex keeps the members current, with play state per user."
      : "Each sync adds what matches the criteria."}
  busy={editor.busy}
  disabled={editor.libraryIds.length === 0}
>
  {#if editor.plex}
    <CollectionKindField
      bind:smart={() => editor.rule.smart, (smart) => editor.switchKind(smart)}
      mixedServers={editor.mixedServers}
      setDecides={editor.generated}
    />
    {#if suggested}
      {const smart = $derived(suggested.kind === "smart")}
      <Notice
        tone="info"
        title={smart
          ? "A smart collection suits these criteria"
          : "A regular collection suits these criteria"}
        message={suggested.reason}
        action={{
          label: smart ? "Switch to smart" : "Switch to regular",
          run: () => editor.switchKind(smart),
        }}
      />
    {/if}
  {/if}
  {#if rule.libraries.length === 0}
    <p class="hint">Choose a library in Setup, then what the collection holds from it.</p>
  {/if}
  {#each entries as entry (entry.library_id)}
    {const result = $derived(
      previewed && preview.data?.libraries.find((each) => each.library_id === entry.library_id),
    )}
    {const name = $derived(libraryName(entry.library_id))}
    {const library = $derived(libraries.find((each) => each.id === entry.library_id))}
    <fieldset
      class="control-box criteria"
      disabled={editor.generated}
      data-tone={settingsState.multipleServers && library
        ? settingsState.server(library.server_id)?.type
        : undefined}
    >
      <legend class="form-label">
        {#if library}<LibraryName {library} />{:else}{name}{/if}
      </legend>
      <CriteriaEditor
        group={inPlace(() => entry.criteria)}
        target={editor.targetOf(entry.library_id)}
        label={rule.libraries.length > 1 ? `${name} criteria` : "Criteria"}
      />
      {#if result}
        <p class="hint">
          {countOf(result.member_count, "member")}{result.members.length > 0
            ? `: ${result.members.join(", ")}${result.member_count > result.members.length ? ", ..." : ""}`
            : ""}
        </p>
        {#if result.tmdb_unread}
          {const one = $derived(result.tmdb_unread === 1)}
          <p class="hint" role="note">
            {`${countOf(result.tmdb_unread, "title")} in ${name} ${one ? "has" : "have"} no TMDB facts yet. The next Full Sync reads them; until then, TMDB conditions cannot match ${one ? "it" : "them"}.`}
          </p>
        {/if}
      {/if}
    </fieldset>
  {/each}
  <div class="preview">
    <div class="actions-row">
      <PendingButton
        type="button"
        class="btn btn-secondary"
        pending={preview.isPending}
        pendingLabel="Previewing..."
        disabled={editor.libraryIds.length === 0}
        onclick={() => preview.mutate({ body: request })}>Preview members</PendingButton
      >
    </div>
    {#if previewed && preview.error}
      <p role="alert">{errorMessage(preview.error, "Could not preview the members")}</p>
    {/if}
  </div>
</DetailForm>

<style>
  .preview {
    display: flex;
    flex-direction: column;
    align-items: flex-start;
    gap: var(--space-2);
  }

  .criteria {
    border-inline-start: 3px solid var(--tone, transparent);
  }

  .criteria legend {
    padding: 0 var(--space-1);
  }
</style>
