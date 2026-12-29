<script lang="ts">
  import { createQuery } from "@tanstack/svelte-query";
  import {
    getCatalogEntryOptions,
    getTmdbCollectionOptions,
    getTmdbItemOptions,
  } from "../../../generated/rest/@tanstack/svelte-query.gen";
  import { CatalogDraft, type CatalogContext } from "../../features/catalogDraft";
  import { collectionPosterField } from "../../utils/collections/collectionPosters";
  import DetailEmpty from "../../components/detail/DetailEmpty.svelte";
  import DetailPanel from "../../components/detail/DetailPanel.svelte";
  import CatalogMembers from "../../components/collections/CatalogMembers.svelte";
  import DataStatus from "../../components/ui/DataStatus.svelte";
  import { slotArtType } from "../../utils/artTypes";
  import { settingsState } from "../../stores/settingsState.svelte";
  import { uiState } from "../../stores/uiState.svelte";
  import { routedCatalogEntry, routedSlot } from "../routes";

  let target = $derived(routedCatalogEntry());
  const query = createQuery(() => ({
    ...getCatalogEntryOptions({ path: target ?? { media_type: "movie", entry_key: "" } }),
    enabled: !!target,
  }));
  let detail = $derived(query.data ?? null);
  let entryTarget = $derived(
    detail ? { media_type: detail.entry.media_type, entry_key: detail.entry_key } : null,
  );
  const draft = new CatalogDraft(() => entryTarget);
  let entry = $derived(detail?.draft ?? detail?.entry);
  let view = $derived(routedSlot());
  let onSeasons = $derived(slotArtType(view) === "season_poster");
  const seasonsQuery = createQuery(() => ({
    ...getTmdbItemOptions({ path: { media_type: "show", tmdb_id: entry?.tmdb_id ?? 0 } }),
    enabled:
      entry?.media_type === "show" &&
      !!entry.tmdb_id &&
      settingsState.current.tmdb_configured &&
      onSeasons,
  }));
  let catalog = $derived.by((): CatalogContext | null => {
    if (!entryTarget || !detail || !entry) return null;
    const seasons = [
      ...new Set(
        [
          ...(seasonsQuery.data?.seasons ?? []),
          ...(detail.entry.seasons ?? []),
          ...(entry.seasons ?? []),
        ].map((season) => season.season_num),
      ),
    ]
      .toSorted((a, b) => a - b)
      .map((season_num) => ({
        season_num,
        title:
          seasonsQuery.data?.seasons.find((season) => season.season_num === season_num)?.title ??
          null,
        poster_url:
          entry.seasons?.find((season) => season.season_num === season_num)?.poster_url ?? null,
        poster_preview_url: null,
      }));
    const posterField =
      entry.media_type === "collection"
        ? collectionPosterField(uiState.catalogPosters)
        : "poster_url";
    return { detail, entry, posterField, target: entryTarget, draft, seasons };
  });
  const membersQuery = createQuery(() => ({
    ...getTmdbCollectionOptions({
      path: { collection_id: entry?.tmdb_id ?? 0 },
      query: { artwork_source: "overturedb" },
    }),
    enabled:
      target?.media_type === "collection" &&
      !!entry?.tmdb_id &&
      settingsState.current.tmdb_configured,
  }));
  $effect(() => {
    uiState.mobileShowDetail = true;
  });
</script>

{#if !target}
  <p role="alert">Invalid catalog entry.</p>
{:else}
  <DataStatus label="catalog entry" {query} />
  {#if entry?.media_type === "show" && onSeasons}
    <DataStatus label="TMDB seasons" query={seasonsQuery} />
  {/if}
  {#if catalog}
    <DetailPanel subject={{ kind: "catalog", catalog }} {view}>
      {#snippet members()}
        {#if target.media_type === "collection"}
          {#if settingsState.current.tmdb_configured}
            <DataStatus label="collection members" query={membersQuery} />
            {#if membersQuery.data}<CatalogMembers members={membersQuery.data.items} />{/if}
          {:else}<p class="text-muted">Configure TMDB to see this collection's members.</p>{/if}
        {/if}
      {/snippet}
    </DetailPanel>
  {:else}
    <DetailEmpty />
  {/if}
{/if}
