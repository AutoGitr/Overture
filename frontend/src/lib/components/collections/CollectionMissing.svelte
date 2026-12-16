<script lang="ts">
  import { createMutation, createQuery } from "@tanstack/svelte-query";
  import {
    getCollectionMissingOptions,
    requestCollectionMissingMutation,
  } from "../../../generated/rest/@tanstack/svelte-query.gen";
  import type { CollectionDetail, CollectionRequestTitle } from "../../../generated/rest/types.gen";
  import { createNotifier } from "../../stores/notificationState.svelte";
  import { getSectionView } from "../../stores/sectionState.svelte";
  import { settingsState } from "../../stores/settingsState.svelte";
  import { errorMessage } from "../../utils/errors";
  import { ARR_NAMES } from "../../features/collections/collectionFormShared.svelte";
  import DataStatus from "../ui/DataStatus.svelte";
  import DetailSection from "../detail/DetailSection.svelte";
  import PendingButton from "../ui/PendingButton.svelte";

  let { collection }: { collection: CollectionDetail } = $props();

  const TITLE = "Missing";
  const view = getSectionView();
  let expanded = $derived(view.isOpen(TITLE));
  const target = $derived({ path: { collection_id: collection.id } });
  const missing = createQuery(() => ({
    ...getCollectionMissingOptions(target),
    // Lists are read from TMDB and MDBList, so only once someone looks.
    enabled: expanded,
  }));
  const request = createMutation(() => requestCollectionMissingMutation());
  const feedback = createNotifier();
  let arrs = $derived(collection.media_types.map((type) => ARR_NAMES[type]).join(" and "));

  async function requestTitles(titles: CollectionRequestTitle[] | null) {
    try {
      const result = await request.mutateAsync({ ...target, body: { titles } });
      const summary = `${result.requested} requested, ${result.present} already held`;
      if (result.errors.length > 0) feedback.error(`${summary}. ${result.errors.join("; ")}`);
      else feedback.success(`${summary}.`);
      await missing.refetch();
    } catch (error) {
      feedback.error(errorMessage(error, `Could not request from ${arrs}`));
    }
  }
</script>

<DetailSection
  collapsible
  title={TITLE}
  description="Titles the collection's lists hold that the library lacks."
>
  <DataStatus
    label="missing titles"
    error={missing.error}
    loading={missing.isFetching}
    hasData={missing.data !== undefined}
    onretry={async () => missing.refetch()}
  />
  {#if missing.data}
    {const data = $derived(missing.data)}
    {#if data.titles.length > 0}
      <ul class="missing">
        {#each data.titles as title (`${title.media_type}:${title.tmdb_id}`)}
          <li>
            <span class="title">{title.title}{title.year ? ` (${title.year})` : ""}</span>
            {#if title.requested}
              <span class="badge badge-muted">In {ARR_NAMES[title.media_type]}</span>
            {:else if title.requestable}
              <button
                type="button"
                class="btn btn-ghost btn-sm"
                disabled={request.isPending}
                aria-label="Request {title.title} from {ARR_NAMES[title.media_type]}"
                onclick={() =>
                  void requestTitles([{ tmdb_id: title.tmdb_id, media_type: title.media_type }])}
                >Request</button
              >
            {/if}
          </li>
        {/each}
      </ul>
      {#if data.truncated}<p class="hint">Only the first 100 are listed.</p>{/if}
      {#if data.requestable}
        <div class="actions-row">
          <PendingButton
            type="button"
            class="btn btn-secondary"
            pending={request.isPending}
            pendingLabel="Requesting..."
            onclick={() => void requestTitles(null)}>Request all from {arrs}</PendingButton
          >
        </div>
      {/if}
    {:else if settingsState.current.tmdb_configured}
      <p class="text-muted">The library holds every title the lists do.</p>
    {:else}
      <p class="text-muted">Set TMDB_READ_ACCESS_TOKEN to list the titles the library lacks.</p>
    {/if}
  {/if}
</DetailSection>

<style>
  /* Each title is as wide as its name and action, so short ones sit close and
     the row wraps only when it is full. */
  .missing {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-1) var(--space-5);
    margin: 0;
    padding: 0;
    list-style: none;
  }

  .missing li {
    display: inline-flex;
    align-items: baseline;
    gap: var(--space-2);
    min-width: 0;
    font-size: var(--text-sm);
  }

  .title {
    min-width: 0;
    overflow-wrap: anywhere;
  }
</style>
