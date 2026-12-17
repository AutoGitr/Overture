<script lang="ts">
  import { CatalogBrowsing } from "../../features/catalog/catalogBrowsing.svelte";
  import LoaderCircle from "@lucide/svelte/icons/loader-circle";
  import { createMutation, createQuery } from "@tanstack/svelte-query";
  import {
    getCatalogSourcesOptions,
    getTmdbCatalogSourcesOptions,
    selectThemeMutation,
    selectTmdbThemeMutation,
  } from "../../../generated/rest/@tanstack/svelte-query.gen";
  import type {
    CatalogDraftUpdate,
    MediaItemRead,
    ThemeSearchResult,
    TmdbItemPreview,
  } from "../../../generated/rest/types.gen";
  import { upsertLibraryItem } from "../../rest/cache";
  import { downloadStageLabel, downloadState } from "../../stores/downloadState.svelte";
  import { createNotifier } from "../../stores/notificationState.svelte";
  import { settingsState } from "../../stores/settingsState.svelte";
  import type { CatalogContext } from "../../features/catalogDraft";
  import { errorMessage } from "../../utils/errors";
  import {
    beginAutoAdvance,
    catalogKey,
    handleThemeSelectionAdvance,
  } from "../../features/autoAdvance";
  import { catalogPageRecord, handleRecordSelectionAdvance } from "../../features/recordAdvance";
  import {
    buildCollectionThemeSearchQuery,
    buildThemeSearchQuery,
    mergeThemeResults,
    themeCandidateVideoIds,
  } from "../../utils/themes/themeSearch";
  import { openPersistedItem } from "../../features/tmdbItems";
  import DataStatus from "../ui/DataStatus.svelte";
  import ThemeSearch from "./ThemeSearch.svelte";

  let {
    item = null,
    preview = null,
    catalog = null,
  }: {
    item?: MediaItemRead | null;
    catalog?: CatalogContext | null;
    /** A TMDB title not yet stored: its first theme selection stores it. */
    preview?: TmdbItemPreview | null;
  } = $props();

  const catalogBrowsing = new CatalogBrowsing();
  let catalogEnabled = $derived(catalogBrowsing.enabled);
  let catalogEntry = $derived(catalog?.entry);
  let subject = $derived(item ?? preview ?? catalogEntry);

  const feedback = createNotifier();
  let downloadingId = $state<string | null>(null);
  const selectThemeRequest = createMutation(() => selectThemeMutation());
  const selectTmdbThemeRequest = createMutation(() => selectTmdbThemeMutation());

  // Active downloads for this item
  let activeDownloads = $derived(
    item ? downloadState.getJobsForItem(item.id).filter((job) => job.job_type === "theme") : [],
  );
  let themeBusy = $derived(
    downloadingId !== null || activeDownloads.some((job) => job.status === "running"),
  );
  // Keyed on the item, so responses stay with the item they were requested for.
  const itemSourcesQuery = createQuery(() => ({
    ...getCatalogSourcesOptions({ path: { item_id: item?.id ?? 0 } }),
    enabled: !!item && !catalog && catalogEnabled,
  }));
  const tmdbSourcesQuery = createQuery(() => ({
    ...getTmdbCatalogSourcesOptions({
      path: { media_type: preview?.media_type ?? "movie", tmdb_id: preview?.tmdb_id ?? 0 },
    }),
    enabled: !!preview && !catalog && catalogEnabled,
  }));
  let publicSourcesQuery = $derived(preview ? tmdbSourcesQuery : itemSourcesQuery);
  let catalogSource = $derived(
    catalogEntry ?? (catalogEnabled ? publicSourcesQuery.data?.item : null),
  );
  // The themes shown whatever is searched for: the current one and the catalog's.
  let candidateVideoIds = $derived(
    themeCandidateVideoIds(
      item?.assets.theme.youtube_id,
      catalog?.detail.entry.youtube_id_overturedb,
      catalogSource?.youtube_id_overturedb,
      catalogSource?.youtube_id_themerrdb,
    ),
  );
  let subjectKey = $derived(
    catalog
      ? `catalog-${catalog.detail.entry.media_type}-${catalog.detail.entry_key}`
      : item
        ? `item-${item.id}`
        : `tmdb-${preview?.media_type}-${preview?.tmdb_id}`,
  );

  /** The subject's current and catalog themes first, then the videos found. */
  function presentResults(results: ThemeSearchResult[]) {
    return mergeThemeResults({
      title: catalogEntry?.title ?? item?.title ?? null,
      theme: catalogEntry
        ? {
            youtube_id: catalogEntry.youtube_id_overturedb,
            youtube_title: null,
            youtube_duration: null,
          }
        : (item?.assets.theme ?? null),
      overtureDbId: catalogSource?.youtube_id_overturedb,
      themerrDbId: catalogSource?.youtube_id_themerrdb,
      searchResults: results,
    });
  }

  /** A catalog theme is a draft; auto-advance then moves on as from any theme. */
  async function saveCatalogTheme(
    context: CatalogContext,
    body: CatalogDraftUpdate,
  ): Promise<boolean> {
    const advanceContext = beginAutoAdvance();
    const saved = await context.draft.save(body);
    if (saved) {
      handleRecordSelectionAdvance(
        catalogKey(context.target),
        "theme",
        advanceContext,
        catalogPageRecord(context),
      );
    }
    return saved;
  }

  /** Chooses a theme for what the panel shows; null until that is known. */
  let selectTheme = $derived.by(() => {
    if (catalog) {
      return async (id: string) => saveCatalogTheme(catalog, { youtube_id_overturedb: id });
    }
    if (preview) return async (id: string) => selectTmdbTheme(preview, id);
    return item && (async (id: string) => selectItemTheme(item, id));
  });

  /** Run *save*, which chooses *youtubeId*, unless a theme is already being chosen. */
  async function choose(
    youtubeId: string,
    failure: string,
    save: (advance: ReturnType<typeof beginAutoAdvance>) => Promise<void>,
  ): Promise<boolean> {
    if (themeBusy) return false;
    const advanceContext = beginAutoAdvance();
    downloadingId = youtubeId;
    feedback.clear();
    try {
      await save(advanceContext);
      return true;
    } catch (error) {
      feedback.error(errorMessage(error, failure));
      return false;
    } finally {
      downloadingId = null;
    }
  }

  async function selectItemTheme(targetItem: MediaItemRead, youtubeId: string) {
    return choose(youtubeId, "Download failed", async (advance) => {
      const result = await selectThemeRequest.mutateAsync({
        path: { item_id: targetItem.id },
        body: { youtube_id: youtubeId },
      });
      // An item without a local folder records the choice and downloads nothing.
      if (result.selection.job_id) {
        downloadState.trackQueuedItemJob({
          jobId: result.selection.job_id,
          mediaItemId: targetItem.id,
          jobType: "theme",
        });
      }
      upsertLibraryItem(result.item);
      handleThemeSelectionAdvance(result.item, advance);
    });
  }

  /** Store a TMDB title with its first theme, then show the item it became. */
  async function selectTmdbTheme(title: TmdbItemPreview, youtubeId: string) {
    return choose(youtubeId, "Selection failed", async (advance) => {
      const result = await selectTmdbThemeRequest.mutateAsync({
        body: { youtube_id: youtubeId },
        path: { media_type: title.media_type, tmdb_id: title.tmdb_id },
      });
      await openPersistedItem(result.item, { theme: true }, advance);
    });
  }

  // OvertureDB says the title has no theme music; a library item then needs none.
  let flaggedNoTheme = $derived(
    catalog ? catalog.entry.no_theme : item !== null && !item.assets.theme.needed,
  );
</script>

<div class="theme-panel">
  {#if catalogEnabled && !catalog}
    <DataStatus
      label="OvertureDB theme"
      error={publicSourcesQuery.error}
      loading={publicSourcesQuery.isFetching}
      hasData={publicSourcesQuery.data !== undefined}
      onretry={async () => publicSourcesQuery.refetch()}
    />
  {/if}

  <!-- Active Downloads -->
  {#each activeDownloads as job (job.job_id)}
    <div class={["download-progress-box", { error: job.status === "failed" }]}>
      <div class="download-progress-label">
        {#if job.status === "running"}
          <LoaderCircle size={14} class="animate-spin" />
        {/if}
        <span>{downloadStageLabel(job)}</span>
      </div>
      <div class="progress-bar progress-bar-sm">
        <div class="progress-bar-fill" style:width="{job.percent}%"></div>
      </div>
    </div>
  {/each}

  {#if flaggedNoTheme}
    <p class="text-muted" role="status">No theme (OvertureDB)</p>
  {:else if catalog}
    {const context = $derived(catalog)}
    <!-- The flag belongs to OvertureDB; a library item takes it on the next catalog sync. -->
    <button
      type="button"
      class="btn btn-secondary btn-sm no-theme"
      disabled={context.draft.busy}
      onclick={() => void saveCatalogTheme(context, { no_theme: true })}>No theme</button
    >
  {/if}

  {#if subject && selectTheme}
    {#key subjectKey}
      <ThemeSearch
        label="Search themes"
        initialQuery={catalogEntry?.media_type === "collection"
          ? buildCollectionThemeSearchQuery(subject.title)
          : buildThemeSearchQuery(
              { title: subject.title, year: subject.year ?? null },
              settingsState.current.theme_search_format,
            )}
        videoIds={candidateVideoIds}
        present={presentResults}
        currentYoutubeId={catalogEntry?.youtube_id_overturedb ??
          item?.assets.theme.youtube_id ??
          null}
        busyVideoId={downloadingId}
        busy={themeBusy || (catalog?.draft.busy ?? false)}
        onselect={selectTheme}
      />
    {/key}
  {/if}
</div>

<style>
  .no-theme {
    align-self: flex-start;
  }

  .theme-panel {
    display: flex;
    flex-direction: column;
    gap: var(--space-4);
  }

  .download-progress-box {
    padding: var(--space-3);
    border-radius: var(--radius-md);
    border-left: 3px solid var(--accent);
    background: var(--bg-secondary);
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
  }

  .download-progress-box.error {
    border-left-color: var(--danger);
  }

  .download-progress-label {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    font-size: var(--text-sm);
    color: var(--text-secondary);
  }
</style>
