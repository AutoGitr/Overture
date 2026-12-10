<script lang="ts">
  import { CollectionDraft } from "../utils/collectionDraft.svelte";
  import { CollectionGroupEditor } from "../utils/collectionGroupEditor.svelte";
  import type { ConfigureEditor } from "./CollectionConfigure.svelte";
  import PendingButton from "./PendingButton.svelte";

  /** Save and Save and Sync for the configure form *formId*, pinned below the page. */
  let { editor, formId }: { editor: ConfigureEditor; formId: string } = $props();

  /**
   * Which save is running, for its pending label. Enter in the form clicks
   * Save, the form's first submit button, so every save starts with a click.
   */
  let syncing = $state(false);
  let group = $derived(
    editor instanceof CollectionGroupEditor ||
      (editor instanceof CollectionDraft && editor.kind === "set"),
  );
</script>

<div class="actions-row" role="group" aria-label="Save">
  {#if editor.blocker}<span class="hint actions-start" role="status">{editor.blocker}</span>{/if}
  <PendingButton
    type="submit"
    form={formId}
    class="btn btn-primary default-submit"
    title={editor.blocker ?? "Save in Overture; its next sync sends it to the server"}
    pending={editor.busy}
    pendingLabel={syncing ? undefined : "Saving..."}
    disabled={!!editor.blocker}
    onclick={() => (syncing = false)}
  >
    Save
  </PendingButton>
  <PendingButton
    type="submit"
    form={formId}
    value="sync"
    class="btn btn-secondary"
    title={editor.blocker ??
      (group
        ? "Save, then open Sync in Operations with only this group chosen"
        : "Save, then open Sync in Operations with only this collection chosen")}
    pending={editor.busy}
    pendingLabel={syncing ? "Saving..." : undefined}
    disabled={!!editor.blocker}
    onclick={() => (syncing = true)}
  >
    Save and Sync
  </PendingButton>
</div>

<style>
  /* Enter submits with the first button, Save, so it comes first and sits last, in the corner. */
  .actions-row :global(.default-submit) {
    order: 1;
  }
</style>
