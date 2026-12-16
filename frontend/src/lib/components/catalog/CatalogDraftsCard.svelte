<script lang="ts">
  import type { CatalogEntryRow } from "../../../generated/rest/types.gen";
  import { confirmAction, createNotifier } from "../../stores/notificationState.svelte";
  import { discardDrafts } from "../../features/catalog/catalogDrafts";
  import { errorMessage } from "../../utils/errors";
  import { countOf } from "../../utils/plural";
  import PopupSection from "../ui/PopupSection.svelte";

  /** Operations on the catalog entries the filters and search match. */
  let { entries }: { entries: CatalogEntryRow[] } = $props();

  let drafted = $derived(entries.filter((entry) => entry.has_draft));
  let busy = $state(false);
  const feedback = createNotifier();

  async function discard() {
    if (busy || drafted.length === 0) return;
    // What the dialog counts is what goes, whatever is drafted while it is open.
    const targets = drafted;
    const confirmed = await confirmAction({
      title: `Discard ${countOf(targets.length, "draft")}?`,
      message: "The local changes to these catalog entries are removed. OvertureDB is unchanged.",
      confirmLabel: "Discard drafts",
      destructive: true,
    });
    if (!confirmed) return;
    busy = true;
    feedback.clear();
    try {
      feedback.success(`Discarded ${countOf(await discardDrafts(targets), "draft")}.`);
    } catch (error) {
      feedback.error(errorMessage(error, "Could not discard the drafts"));
    } finally {
      busy = false;
    }
  }
</script>

<PopupSection
  label="Bulk operations"
  description="For the {countOf(entries.length, 'entry', 'entries')} the filters and search match."
>
  <button
    type="button"
    class="btn btn-danger btn-sm"
    disabled={busy || drafted.length === 0}
    onclick={() => void discard()}>Discard drafts ({drafted.length})</button
  >
</PopupSection>
