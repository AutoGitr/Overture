<script lang="ts">
  import imdbIcon from "../../../assets/icons/imdb.svg";
  import mediuxIcon from "../../../assets/icons/mediux.svg";
  import tmdbIcon from "../../../assets/icons/tmdb.svg";
  import tpdbIcon from "../../../assets/icons/tpdb.svg";
  import tvdbIcon from "../../../assets/icons/tvdb.png";
  import youtubeIcon from "../../../assets/icons/youtube.svg";
  import type { ArtType } from "../../../generated/rest/types.gen";
  import type { ItemView } from "../../router/routes";
  import { settingsState } from "../../stores/settingsState.svelte";
  import {
    type DetailSubject,
    buildImdbUrl,
    buildMediuxUrl,
    buildPosterDbUrl,
    buildTmdbUrl,
    buildTvdbUrl,
  } from "../../utils/externalLinks";
  import {
    buildCollectionThemeSearchQuery,
    buildThemeSearchQuery,
    youtubeSearchUrl,
  } from "../../utils/themes/themeSearch";
  import IdBadge from "../ui/IdBadge.svelte";

  /**
   * Links to the subject on the sites its identifiers name, and to where the
   * open section's art or theme can be searched for.
   */
  let {
    subject,
    mode,
    artType,
    season,
  }: {
    subject: DetailSubject | null;
    mode: ItemView["mode"];
    artType: ArtType;
    /** The season drilled into, whose page the TMDB link opens. */
    season: { season_num: number } | null;
  } = $props();

  let tmdbUrl = $derived(buildTmdbUrl(subject, mode, artType, season));
  let tvdbUrl = $derived(buildTvdbUrl(subject));
  let youtubeUrl = $derived(
    subject && mode === "themes"
      ? youtubeSearchUrl(
          subject.media_type === "collection"
            ? buildCollectionThemeSearchQuery(subject.title)
            : buildThemeSearchQuery(subject, settingsState.current.theme_search_format),
        )
      : null,
  );
  let posterDbUrl = $derived(mode === "art" ? buildPosterDbUrl(subject) : null);
  let mediuxUrl = $derived(mode === "art" ? buildMediuxUrl(subject) : null);
</script>

{#if tmdbUrl}
  <IdBadge href={tmdbUrl} title="The Movie Database" icon={tmdbIcon} alt="TMDb" />
{/if}
{#if tvdbUrl}
  <IdBadge href={tvdbUrl} title="TheTVDB" icon={tvdbIcon} alt="TVDB" />
{/if}
{#if subject?.imdb_id}
  <IdBadge href={buildImdbUrl(subject.imdb_id)} title="IMDb" icon={imdbIcon} alt="IMDb" />
{/if}
{#if youtubeUrl}
  <IdBadge href={youtubeUrl} title="Search YouTube" icon={youtubeIcon} alt="YouTube" />
{/if}
{#if posterDbUrl}
  <IdBadge href={posterDbUrl} title="The Poster Database" icon={tpdbIcon} alt="TPDb" />
{/if}
{#if mediuxUrl}
  <IdBadge href={mediuxUrl} title="Mediux" icon={mediuxIcon} alt="Mediux" />
{/if}
