<script lang="ts">
  import { countOf } from "../../utils/plural";
  import type {
    MediaItemRead,
    SeasonRead,
    TmdbItemPreview,
    TmdbSeasonPreview,
  } from "../../../generated/rest/types.gen";
  import { createTitleSeasons } from "../../rest/queries";
  import { goToCatalogEntry, goToSeason } from "../../router/routes";
  import type { CatalogContext } from "../../features/catalogDraft";
  import { remotePosterUrl, seasonPosterUrls } from "../../rest/artDisplay";
  import { MEDIA_ICONS } from "../../utils/mediaIcons";
  import PosterCard from "./PosterCard.svelte";
  import DataStatus from "../ui/DataStatus.svelte";
  import ImageGrid from "../ui/ImageGrid.svelte";

  let {
    item,
    preview,
    catalog = null,
  }: {
    item: MediaItemRead | null;
    preview: TmdbItemPreview | null;
    catalog?: CatalogContext | null;
  } = $props();

  let subject = $derived(item ?? preview);
  const titleSeasons = createTitleSeasons(() => ({ item, preview, catalog }));
  const seasonsQuery = titleSeasons.query;
  let seasons = $derived(titleSeasons.seasons);
  let seasonsLoaded = $derived(titleSeasons.loaded);

  function posterUrls(season: SeasonRead | TmdbSeasonPreview) {
    return "id" in season
      ? seasonPosterUrls(item, season)
      : { src: remotePosterUrl(season), fallbackSrc: null };
  }

  function drillInto(season: SeasonRead | TmdbSeasonPreview) {
    if (catalog) {
      goToCatalogEntry(catalog.target, {
        mode: "art",
        artSubTab: "seasons",
        drillSeasonNum: season.season_num,
      });
    } else if (subject) goToSeason(subject, season);
  }
</script>

<div class="season-grid">
  {#if item}
    <DataStatus
      label="seasons"
      error={seasonsQuery.error}
      loading={seasonsQuery.isFetching}
      hasData={seasonsQuery.data !== undefined}
      onretry={async () => seasonsQuery.refetch()}
    />
  {/if}
  {#if seasonsLoaded && seasons.length === 0}
    <div class="empty-state">
      <MEDIA_ICONS.season size={32} />
      <p>No seasons found</p>
    </div>
  {:else if seasons.length > 0}
    <ImageGrid>
      {#each seasons as season (season.season_num)}
        {const { src, fallbackSrc } = $derived(posterUrls(season))}

        <PosterCard
          title={season.title || `Season ${season.season_num}`}
          icon={MEDIA_ICONS.season}
          {src}
          {fallbackSrc}
          onselect={() => drillInto(season)}
          meta={"episode_count" in season && season.episode_count
            ? countOf(season.episode_count, "episode")
            : null}
        />
      {/each}
    </ImageGrid>
  {/if}
</div>

<style>
  .season-grid {
    display: flex;
    flex-direction: column;
  }

  .empty-state {
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    gap: var(--space-3);
    padding: var(--space-10);
    color: var(--text-tertiary);
  }
</style>
