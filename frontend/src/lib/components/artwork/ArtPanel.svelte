<script lang="ts">
  import ChevronRight from "@lucide/svelte/icons/chevron-right";
  import { artSlot, slotArtType, slotSeason, type Slot } from "../../utils/artTypes";
  import {
    createSubjectSeasons,
    subjectKey,
    subjectRecord,
    type DetailSubject,
  } from "../../features/detailSubject";
  import type { ArtSlotTarget } from "../../features/tmdbItems";
  import ArtSlotPanel from "./ArtSlotPanel.svelte";
  import DataStatus from "../ui/DataStatus.svelte";

  let {
    subject,
    view,
    onopen,
  }: {
    subject: DetailSubject;
    view: Exclude<Slot, "theme" | "seasons">;
    /** Open a season's art, or the list of seasons. */
    onopen: (slot: Slot) => void;
  } = $props();

  let artType = $derived(slotArtType(view));
  let drillSeasonNum = $derived(slotSeason(view));
  const titleSeasons = createSubjectSeasons(() => subject);
  const seasonsQuery = titleSeasons.query;
  let seasons = $derived(titleSeasons.seasons);
  let seasonsLoaded = $derived(titleSeasons.loaded);
  let drillSeason = $derived(
    seasons.find((season) => season.season_num === drillSeasonNum) ??
      (subject.kind === "catalog" && drillSeasonNum !== null
        ? { season_num: drillSeasonNum, title: `Season ${drillSeasonNum}` }
        : null),
  );
  let seasonId = $derived(
    seasonsQuery.data?.find((season) => season.season_num === drillSeason?.season_num)?.id ?? null,
  );

  let target = $derived.by((): ArtSlotTarget | null => {
    if (subject.kind === "catalog") {
      return {
        kind: "catalog",
        artType,
        catalog: subject.catalog,
        seasonNum: drillSeasonNum,
      };
    }
    if (artType === "season_poster" && !drillSeason) return null;
    if (subject.kind === "tmdb") {
      const { media_type: mediaType, tmdb_id: tmdbId } = subject.preview;
      return { kind: "tmdb", artType, mediaType, tmdbId, seasonNum: drillSeasonNum };
    }
    // A choice is saved into the full record, which follows the summary.
    return subject.item
      ? { kind: "item", artType, itemId: subject.item.id, seasonNum: drillSeasonNum, seasonId }
      : null;
  });

  $effect(() => {
    if (artType === "season_poster" && seasonsLoaded && !drillSeason) onopen("seasons");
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
    return season && (() => onopen(artSlot("season_poster", season.season_num)));
  }
</script>

<div class="art-panel">
  {#if artType === "season_poster" && subject.kind === "item"}
    <DataStatus label="season" query={seasonsQuery} />
  {/if}
  {#if drillSeason}
    <div class="header-row">
      <nav class="breadcrumbs">
        <button type="button" class="breadcrumb-link" onclick={() => onopen("seasons")}
          >{subjectRecord(subject).title}</button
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

  {#if target}
    <!-- Each slot owns its in-flight requests and transient UI state. -->
    {#key `${subjectKey(subject)}:${view}:${seasonId}`}
      <ArtSlotPanel slot={target} />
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
