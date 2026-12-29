<script lang="ts">
  import { createMutation, createQuery } from "@tanstack/svelte-query";
  import {
    listPresetUsesOptions,
    listPresetUsesQueryKey,
    reviewPresetUseMutation,
  } from "../../../generated/rest/@tanstack/svelte-query.gen";
  import { queryClient } from "../../rest/queryClient";
  import { createNotifier } from "../../stores/notificationState.svelte";
  import Notice from "../ui/Notice.svelte";

  let {
    subject,
    onreviewed,
  }: {
    /** A collection, or the group a set was saved into. */
    subject: { collection_id: number } | { group: string };
    /** Load what taking OvertureDB's changes saved into the form. */
    onreviewed: () => Promise<void>;
  } = $props();

  const uses = createQuery(() => listPresetUsesOptions());
  const request = createMutation(() => reviewPresetUseMutation());
  const feedback = createNotifier();
  /** The preset item it was saved from, if any, and what OvertureDB has changed in that since. */
  let use = $derived(
    uses.data?.uses.find((entry) =>
      "group" in subject
        ? entry.group === subject.group
        : entry.collection_id === subject.collection_id,
    ),
  );

  /** Take OvertureDB's changes, or keep what was saved as it is. */
  async function review(take: boolean) {
    if (
      !(await feedback.attempt("Could not review the preset's changes", async () => {
        await request.mutateAsync({ body: { ...subject, take } });
        await queryClient.invalidateQueries({ queryKey: listPresetUsesQueryKey() });
      }))
    ) {
      return;
    }
    await onreviewed();
  }
</script>

{#if use}
  {const source = $derived(`${use.preset_title ?? use.preset_id} preset: ${use.item}`)}
  {#if use.gone}
    <Notice
      tone="warning"
      title="OvertureDB no longer publishes it"
      message="It came from the {source}. What was saved stays as it is."
      action={{ label: "Stop tracking", run: () => void review(false), pending: request.isPending }}
    />
  {:else if use.changes.length > 0}
    <Notice
      tone="info"
      title="OvertureDB changed its preset"
      message="The {source} has new {use.changes.join(
        ', ',
      )}. Taking them changes only those; everything else stays as you have it."
      action={{ label: "Take changes", run: () => void review(true), pending: request.isPending }}
    >
      <button
        type="button"
        class="btn btn-ghost btn-sm"
        disabled={request.isPending}
        onclick={() => void review(false)}>Keep mine</button
      >
    </Notice>
  {:else}
    <p class="hint">From OvertureDB's {source}; changes OvertureDB makes to it show here.</p>
  {/if}
{/if}
