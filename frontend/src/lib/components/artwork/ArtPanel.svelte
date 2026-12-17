<script lang="ts">
  import ChevronRight from "@lucide/svelte/icons/chevron-right";
  import type { ArtType, MediaItemRead, TmdbItemPreview } from "../../../generated/rest/types.gen";
  import { createTitleSeasons } from "../../rest/queries";
  import { seasonView, type ItemView } from "../../router/routes";
  import type { CatalogContext } from "../../features/catalogDraft";
  import type { ArtSlotTarget } from "../../features/tmdbItems";
  import ArtSlotPanel from "./ArtSlotPanel.svelte";
  import DataStatus from "../ui/DataStatus.svelte";

  let {
    item,
    preview,
    artType,
    drillSeasonNum,
    catalog = null,
    onview,
  }: {
    item: MediaItemRead | null;
    preview: TmdbItemPreview | null;
    artType: ArtType;
    drillSeasonNum: number | null;
    catalog?: CatalogContext | null;
    /** Open a season's art, or the list of seasons. */
    onview: (view: ItemView) => void;
  } = $props();

  let subject = $derived(item ?? preview ?? catalog?.entry);
  const titleSeasons = createTitleSeasons(() => ({ item, preview, catalog }));
  const seasonsQuery = titleSeasons.query;
  let seasons = $derived(titleSeasons.seasons);
  let seasonsLoaded = $derived(titleSeasons.loaded);
  let drillSeason = $derived(
    seasons.find((season) => season.season_num === drillSeasonNum) ??
      (catalog && drillSeasonNum !== null
        ? { season_num: drillSeasonNum, title: `Season ${drillSeasonNum}` }
        : null),
  );
  let seasonId = $derived(
    seasonsQuery.data?.find((season) => season.season_num === drillSeason?.season_num)?.id ?? null,
  );

  let slot = $derived.by((): ArtSlotTarget | null => {
    if (catalog) {
      return {
        kind: "catalog",
        artType,
        catalog,
        seasonNum: drillSeasonNum,
      };
    }
    if (artType === "season_poster" && !drillSeason) return null;
    if (item) return { kind: "item", artType, itemId: item.id, seasonId };
    if (!preview) return null;
    return {
      kind: "tmdb",
      artType,
      mediaType: preview.media_type,
      tmdbId: preview.tmdb_id,
      seasonNum: drillSeason?.season_num ?? null,
    };
  });
  let slotKey = $derived(
    slot?.kind === "item"
      ? `${slot.itemId}-${artType}-${slot.seasonId ?? ""}`
      : slot?.kind === "catalog"
        ? `catalog-${slot.catalog.detail.entry.media_type}-${slot.catalog.detail.entry_key}-${artType}-${slot.seasonNum ?? ""}`
        : `tmdb-${slot?.mediaType}-${slot?.tmdbId}-${artType}-${slot?.seasonNum ?? ""}`,
  );

  $effect(() => {
    if (catalog || artType !== "season_poster") return;
    if (subject && seasonsLoaded && !drillSeason) onview(seasonView(null));
  });

  let seasonIndex = $derived(
    seasons.findIndex((season) => season.season_num === drillSeason?.season_num),
  );

  /** The listed seasons before and after the one shown. */
  let neighbours = $derived({
    Prev: opens(seasons[seasonIndex - 1]),
    Next: opens(seasonIndex === -1 ? undefined : seasons[seasonIndex + 1]),
  });

  function opens(season: { season_num: number } | undefined) {
    return season && (() => onview(seasonView(season.season_num)));
  }
</script>

<div class="art-panel">
  {#if artType === "season_poster" && item}
    <DataStatus
      label="season"
      error={seasonsQuery.error}
      loading={seasonsQuery.isFetching}
      hasData={seasonsQuery.data !== undefined}
      onretry={async () => seasonsQuery.refetch()}
    />
  {/if}
  {#if subject && drillSeason}
    <div class="header-row">
      <nav class="breadcrumbs">
        <button type="button" class="breadcrumb-link" onclick={() => onview(seasonView(null))}
          >{subject.title}</button
        >
        <ChevronRight size={12} />
        <span class="breadcrumb-current"
          >{drillSeason.title || `Season ${drillSeason.season_num}`}</span
        >
      </nav>
      <div class="nav-buttons">
        {#each Object.entries(neighbours) as [label, open] (label)}
          <button type="button" class="btn btn-secondary btn-sm" disabled={!open} onclick={open}
            >{label}</button
          >
        {/each}
      </div>
    </div>
  {/if}

  {#if slot}
    <!-- Each slot owns its in-flight requests and transient UI state. -->
    {#key slotKey}
      <ArtSlotPanel {slot} {item} />
    {/key}
  {/if}
</div>

<style>
  .art-panel {
    display: flex;
    flex-direction: column;
    gap: var(--space-5);
  }

  .breadcrumbs {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    font-size: var(--text-sm);
    color: var(--text-tertiary);
  }

  .breadcrumb-link {
    color: var(--accent);
    font-size: var(--text-sm);
  }
  @media (hover: hover) {
    .breadcrumb-link:hover {
      text-decoration: underline;
    }
  }

  .breadcrumb-current {
    color: var(--text-primary);
  }

  .header-row {
    display: flex;
    justify-content: space-between;
    align-items: center;
  }

  .nav-buttons {
    display: flex;
    gap: var(--space-2);
  }

  .nav-buttons .btn {
    padding: var(--space-1) var(--space-3);
  }
</style>
