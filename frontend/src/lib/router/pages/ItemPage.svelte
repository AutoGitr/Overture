<script lang="ts">
  import { createQuery } from "@tanstack/svelte-query";
  import { onMount } from "svelte";
  import {
    getItemOptions,
    getTmdbItemOptions,
  } from "../../../generated/rest/@tanstack/svelte-query.gen";
  import DataStatus from "../../components/ui/DataStatus.svelte";
  import DetailEmpty from "../../components/detail/DetailEmpty.svelte";
  import DetailPanel from "../../components/detail/DetailPanel.svelte";
  import { findCachedLibraryItem } from "../../rest/cache";
  import { isApiError } from "../../rest/transport";
  import { uiState } from "../../stores/uiState.svelte";
  import { preloadNext } from "../../features/autoAdvance";
  import type { DetailSubject } from "../../features/detailSubject";
  import { goToLibrary, replaceWithItem, routedItem, routedSlot } from "../routes";

  let routed = $derived(routedItem());
  let itemId = $derived(routed?.kind === "item" ? routed.id : 0);
  let tmdbId = $derived(routed?.kind === "tmdb" ? routed.tmdbId : 0);
  let view = $derived(routedSlot());

  const itemQuery = createQuery(() => ({
    ...getItemOptions({ path: { item_id: itemId } }),
    enabled: itemId > 0,
  }));
  // A TMDB title opens unsaved until its first selection stores it.
  const previewQuery = createQuery(() => ({
    ...getTmdbItemOptions({ path: { media_type: uiState.sidebarTab, tmdb_id: tmdbId } }),
    enabled: tmdbId > 0,
  }));
  let activeQuery = $derived(tmdbId ? previewQuery : itemQuery);

  // A query briefly keeps the previous route's data while its key changes, so
  // only data for the routed ID is shown. The list summary renders header and
  // artwork immediately while full copies, deliveries and candidates load.
  let item = $derived(itemQuery.data?.id === itemId ? itemQuery.data : null);
  let shown = $derived(
    item ?? (itemId > 0 && !itemQuery.isError ? findCachedLibraryItem(itemId) : null),
  );
  // A stale cached title may since have been stored, so it waits for the
  // re-check rather than opening as new; a fresh one opens at once.
  let checkedPreview = $derived(
    previewQuery.data?.tmdb_id === tmdbId &&
      previewQuery.data.media_type === uiState.sidebarTab &&
      (previewQuery.isFetchedAfterMount || !previewQuery.isStale)
      ? previewQuery.data
      : null,
  );
  let subject = $derived.by((): DetailSubject | null => {
    if (shown) return { kind: "item", shown, item };
    return checkedPreview?.existing_item_id === null
      ? { kind: "tmdb", preview: checkedPreview }
      : null;
  });

  onMount(() => {
    uiState.mobileShowDetail = true;
  });

  // Auto-advance opens the next item from here: its images load meanwhile.
  $effect(() => {
    if (shown) preloadNext();
  });

  // A title that is already stored opens as its item.
  $effect(() => {
    const existingId = checkedPreview?.existing_item_id;
    if (checkedPreview && existingId != null) {
      replaceWithItem({ ...checkedPreview, id: existingId }, view);
    }
  });

  $effect(() => {
    if (isApiError(activeQuery.error) && activeQuery.error.status === 404) {
      goToLibrary(uiState.sidebarTab);
    }
  });
</script>

<DataStatus
  label={tmdbId ? "TMDB title" : "item"}
  query={activeQuery}
  hasData={!!(shown ?? checkedPreview)}
/>
{#if subject}
  <DetailPanel {subject} {view} />
{:else}
  <DetailEmpty />
{/if}
