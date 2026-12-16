<script lang="ts">
  import type { LibrarySectionRead } from "../../../generated/rest/types.gen";
  import { countOf } from "../../utils/plural";
  import type { CollectionDraft } from "../../features/collections/collectionDraft.svelte";
  import type { CollectionEditor } from "../../features/collections/collectionEditor.svelte";
  import { switchKind } from "../../features/collections/collectionFormShared.svelte";
  import { errorMessage } from "../../utils/errors";
  import { inLibraryOrder, libraryScope } from "../../features/libraries.svelte";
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

  let capabilities = $derived(editor.capabilities.data);
  // The editor owns its rule, so its criteria are bound here rather than through `editor`.
  let rule = $derived(editor.rule);

  function scopeOf(id: string) {
    const library = libraries.find((each) => each.id === id);
    return library ? libraryScope(library) : id;
  }

  function libraryName(id: string) {
    const library = libraries.find((each) => each.id === id);
    return library ? settingsState.libraryLabel(library) : id;
  }
  let entries = $derived(inLibraryOrder(libraries, rule.libraries, (entry) => entry.library_id));
  let recommendation = $derived(editor.preview.recommendation);
  /** A kind the criteria need that the collection is not, which the preview found;
   * a generated collection's set decides its kind, so none is suggested for it. */
  let suggested = $derived.by(() => {
    if (editor.generated || !recommendation) return null;
    const recommendsSmart = recommendation.kind === "smart";
    return recommendsSmart === editor.rule.smart ? null : recommendation;
  });
</script>

<DetailForm
  collapsible
  title="Content"
  description={editor.generated
    ? "Its group's set decides the criteria."
    : editor.smart
      ? "Plex keeps the members current, with play state per user."
      : "Each sync adds what matches the criteria."}
  busy={editor.busy}
  disabled={editor.libraryIds.length === 0}
>
  {#if capabilities?.smart}
    <CollectionKindField
      bind:smart={() => editor.rule.smart, (smart) => switchKind(editor, smart)}
      mixedServers={capabilities.server_types.some((server) => server !== "plex")}
      decidedBy={editor.generated
        ? "Its group's set decides whether its collections are smart."
        : null}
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
          run: () => switchKind(editor, smart),
        }}
      />
    {/if}
  {/if}
  {#if rule.libraries.length === 0}
    <p class="hint">Choose a library in Setup, then what the collection holds from it.</p>
  {/if}
  {#each entries as entry (entry.library_id)}
    {const mediaType = $derived(editor.typeOf(entry.library_id))}
    {const result = $derived(editor.preview.resultFor(entry.library_id))}
    {const name = $derived(libraryName(entry.library_id))}
    {const library = $derived(libraries.find((each) => each.id === entry.library_id))}
    <fieldset
      class="criteria"
      disabled={editor.generated}
      data-server={settingsState.multipleServers && library
        ? settingsState.server(library.server_id)?.type
        : undefined}
    >
      <legend class="form-label">
        {#if library}<LibraryName {library} />{:else}{name}{/if}
      </legend>
      <CriteriaEditor
        bind:group={entry.criteria}
        fields={editor.fieldsFor(entry.library_id)}
        sources={editor.options.forLibrary(entry.library_id, mediaType)?.sources ?? []}
        {mediaType}
        libraryId={entry.library_id}
        scope={scopeOf(entry.library_id)}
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
        pending={editor.preview.pending}
        pendingLabel="Previewing..."
        disabled={editor.libraryIds.length === 0}
        onclick={() => editor.preview.run()}>Preview members</PendingButton
      >
    </div>
    {#if editor.preview.error}
      <p role="alert">{errorMessage(editor.preview.error, "Could not preview the members")}</p>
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
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
    min-width: 0;
    margin: 0;
    padding: var(--space-3);
    border: var(--border-subtle);
    border-inline-start: 3px solid var(--server-colour, transparent);
    border-radius: var(--radius-md);
  }

  .criteria legend {
    padding: 0 var(--space-1);
  }
</style>
