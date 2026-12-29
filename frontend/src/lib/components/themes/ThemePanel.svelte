<script lang="ts">
  import { CatalogBrowsing } from "../../features/catalog/catalogBrowsing.svelte";
  import LoaderCircle from "@lucide/svelte/icons/loader-circle";
  import { createMutation } from "@tanstack/svelte-query";
  import {
    selectThemeMutation,
    selectTmdbThemeMutation,
  } from "../../../generated/rest/@tanstack/svelte-query.gen";
  import type {
    CatalogDraftUpdate,
    MediaItemRead,
    TmdbItemPreview,
  } from "../../../generated/rest/types.gen";
  import { upsertLibraryItem } from "../../rest/cache";
  import { downloadStageLabel, downloadState } from "../../stores/downloadState.svelte";
  import { createNotifier } from "../../stores/notificationState.svelte";
  import { settingsState } from "../../stores/settingsState.svelte";
  import type { CatalogContext } from "../../features/catalogDraft";
  import { subjectRecord, type DetailSubject } from "../../features/detailSubject";
  import {
    advance,
    beginAutoAdvance,
    openStored,
    type AdvanceContext,
  } from "../../features/autoAdvance";
  import { catalogPageRecord, itemRecord } from "../../features/advanceRecords";
  import {
    buildCollectionThemeSearchQuery,
    buildThemeSearchQuery,
  } from "../../utils/themes/themeSearch";
  import ThemeSearch from "./ThemeSearch.svelte";

  let { subject }: { subject: DetailSubject } = $props();

  const catalogBrowsing = new CatalogBrowsing();
  let record = $derived(subjectRecord(subject));
  let item = $derived(subject.kind === "item" ? subject.item : null);
  let catalog = $derived(subject.kind === "catalog" ? subject.catalog : null);

  const feedback = createNotifier();
  let downloadingId = $state<string | null>(null);
  const selectThemeRequest = createMutation(() => selectThemeMutation());
  const selectTmdbThemeRequest = createMutation(() => selectTmdbThemeMutation());

  // Active downloads for this item
  let activeDownloads = $derived(
    item ? downloadState.getJobsForItem(item.id).filter((job) => job.asset === "theme") : [],
  );
  let themeBusy = $derived(
    downloadingId !== null || activeDownloads.some((job) => job.status === "running"),
  );
  /** The subject's current theme; a catalog entry's is its draft's. */
  let theme = $derived(
    catalog
      ? {
          youtube_id: catalog.entry.youtube_id_overturedb,
          youtube_title: null,
          youtube_duration: null,
        }
      : (item?.assets.theme ?? null),
  );
  // What OvertureDB holds for the subject, offered while it is enabled.
  let published = $derived.by(() => {
    if (catalog) return catalog.detail.entry;
    if (!catalogBrowsing.enabled) return null;
    return subject.kind === "tmdb" ? subject.preview : item;
  });

  /** A catalog theme is a draft; auto-advance then moves on as from any theme. */
  async function saveCatalogTheme(
    entry: CatalogContext,
    body: CatalogDraftUpdate,
  ): Promise<boolean> {
    const context = beginAutoAdvance();
    const saved = await entry.draft.save(body);
    if (saved) await advance(context, "theme", () => catalogPageRecord(entry));
    return saved;
  }

  /** Chooses a theme for what the panel shows; null until that is known. */
  let selectTheme = $derived.by(() => {
    if (catalog) {
      return async (id: string) => saveCatalogTheme(catalog, { youtube_id_overturedb: id });
    }
    if (subject.kind === "tmdb") {
      const { preview } = subject;
      return async (id: string) => selectTmdbTheme(preview, id);
    }
    return item && (async (id: string) => selectItemTheme(item, id));
  });

  /** Run *save*, which chooses *youtubeId*, unless a theme is already being chosen. */
  async function choose(
    youtubeId: string,
    failure: string,
    save: (context: AdvanceContext) => Promise<void>,
  ): Promise<boolean> {
    if (themeBusy) return false;
    const context = beginAutoAdvance();
    downloadingId = youtubeId;
    const saved = await feedback.attempt(failure, async () => save(context));
    downloadingId = null;
    return saved;
  }

  async function selectItemTheme(targetItem: MediaItemRead, youtubeId: string) {
    return choose(youtubeId, "Download failed", async (context) => {
      const result = await selectThemeRequest.mutateAsync({
        path: { item_id: targetItem.id },
        body: { youtube_id: youtubeId },
      });
      // An item without a local folder records the choice and downloads nothing.
      if (result.selection.job_id) {
        downloadState.trackQueued(result.selection.job_id, {
          asset: "theme",
          media_item_id: targetItem.id,
        });
      }
      upsertLibraryItem(result.item);
      await advance(context, "theme", () => itemRecord(result.item));
    });
  }

  /** Store a TMDB title with its first theme, then show the item it became. */
  async function selectTmdbTheme(title: TmdbItemPreview, youtubeId: string) {
    return choose(youtubeId, "Selection failed", async (context) => {
      const result = await selectTmdbThemeRequest.mutateAsync({
        body: { youtube_id: youtubeId },
        path: { media_type: title.media_type, tmdb_id: title.tmdb_id },
      });
      await openStored(context, result.item, "theme");
    });
  }

  // OvertureDB says the title has no theme music; a library item then needs none.
  let flaggedNoTheme = $derived(
    catalog ? catalog.entry.no_theme : item !== null && !item.assets.theme.needed,
  );
</script>

<div class="theme-panel">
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

  {#if selectTheme}
    <ThemeSearch
      label="Search themes"
      initialQuery={record.media_type === "collection"
        ? buildCollectionThemeSearchQuery(record.title)
        : buildThemeSearchQuery(
            { title: record.title, year: record.year },
            settingsState.current.theme_search_format,
          )}
      candidates={{
        title: record.title,
        theme,
        overturedb: published?.youtube_id_overturedb ?? null,
        themerrdb: published?.youtube_id_themerrdb ?? null,
      }}
      busyVideoId={downloadingId}
      busy={themeBusy || (catalog?.draft.busy ?? false)}
      onselect={selectTheme}
    />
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
