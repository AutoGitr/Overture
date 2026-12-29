<script lang="ts">
  import { countOf } from "../../utils/plural";
  import type { SeasonRead, TmdbSeasonPreview } from "../../../generated/rest/types.gen";
  import { createSubjectSeasons, type DetailSubject } from "../../features/detailSubject";
  import { remotePosterUrl, seasonPosterUrls } from "../../rest/artDisplay";
  import { artSlot, type Slot } from "../../utils/artTypes";
  import { MEDIA_ICONS } from "../../utils/mediaIcons";
  import PosterCard from "./PosterCard.svelte";
  import DataStatus from "../ui/DataStatus.svelte";
  import ImageGrid from "../ui/ImageGrid.svelte";

  let {
    subject,
    onopen,
  }: {
    subject: DetailSubject;
    /** Open a season's art. */
    onopen: (slot: Slot) => void;
  } = $props();

  const titleSeasons = createSubjectSeasons(() => subject);
  const seasonsQuery = titleSeasons.query;
  let seasons = $derived(titleSeasons.seasons);
  let seasonsLoaded = $derived(titleSeasons.loaded);

  let stored = $derived(subject.kind === "item" ? subject.shown : null);

  function posterUrls(season: SeasonRead | TmdbSeasonPreview) {
    return "id" in season
      ? seasonPosterUrls(stored, season)
      : { src: remotePosterUrl(season), fallbackSrc: null };
  }
</script>

<div class="season-grid">
  {#if stored}
    <DataStatus label="seasons" query={seasonsQuery} />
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
          onselect={() => onopen(artSlot("season_poster", season.season_num))}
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
