<script lang="ts">
  import Database from "@lucide/svelte/icons/database";
  import { createQuery } from "@tanstack/svelte-query";
  import type { Snippet } from "svelte";
  import { getCatalogItemIssueOptions } from "../../../generated/rest/@tanstack/svelte-query.gen";
  import type {
    MediaItemRead,
    MediaItemSummary,
    TmdbItemPreview,
  } from "../../../generated/rest/types.gen";
  import type { CatalogContext } from "../../features/catalogDraft";
  import { createSeasonsQuery, createServerLinks } from "../../rest/queries";
  import {
    goToItemView,
    goToCatalogEntry,
    goToCollection,
    goToItem,
    viewArtType,
    type ArtSubTab,
    type ItemView,
  } from "../../router/routes";
  import { artPreviewState } from "../../stores/artPreviewState.svelte";
  import { downloadState } from "../../stores/downloadState.svelte";
  import { settingsState } from "../../stores/settingsState.svelte";
  import { uiState } from "../../stores/uiState.svelte";
  import { catalogLocalArtUrl, itemArtDisplayUrl, remotePosterUrl } from "../../rest/artDisplay";
  import { MEDIA_ICONS } from "../../utils/mediaIcons";
  import { CatalogBrowsing } from "../../features/catalog/catalogBrowsing.svelte";
  import { ItemRecordActions } from "../../features/itemRecordActions.svelte";
  import { catalogStatus, statusTone } from "../../utils/sidebar/sidebarShared";
  import { deliveryNote, holdsSomething } from "../../utils/artwork/assetDeliveries";
  import CollectionBadge from "./CollectionBadge.svelte";
  import ContributeIssueLink from "./ContributeIssueLink.svelte";
  import ArtPanel from "../artwork/ArtPanel.svelte";
  import ArtCategoryTabs, { ART_TABS } from "../artwork/ArtCategoryTabs.svelte";
  import DetailRecordActions from "./DetailRecordActions.svelte";
  import DetailPanelBase from "./DetailPanelBase.svelte";
  import IdBadge from "../ui/IdBadge.svelte";
  import ExternalLinkBadges from "./ExternalLinkBadges.svelte";
  import ServerLinkBadges, { serverLinkTitle } from "./ServerLinkBadges.svelte";
  import PasteArtButton from "../artwork/PasteArtButton.svelte";
  import UploadArtButton from "../artwork/UploadArtButton.svelte";
  import SeasonGrid from "./SeasonGrid.svelte";
  import AssetModeTabs from "./AssetModeTabs.svelte";
  import ThemePanel from "../themes/ThemePanel.svelte";

  const serverTitle = (serverId: number) => settingsState.serverTitle(serverId);

  let {
    item = null,
    summary = null,
    preview = null,
    catalog = null,
    members,
    emptyMessage,
    view = { mode: "art", artSubTab: "poster", drillSeasonNum: null },
  }: {
    item?: MediaItemRead | null;
    summary?: MediaItemSummary | null;
    /** A TMDB title open before its first selection stores it as an item. */
    preview?: TmdbItemPreview | null;
    catalog?: CatalogContext | null;
    members?: Snippet;
    emptyMessage?: string;
    view?: ItemView;
  } = $props();

  const catalogBrowsing = new CatalogBrowsing();

  const actions = new ItemRecordActions(() => item);
  const itemIssue = createQuery(() => ({
    ...getCatalogItemIssueOptions({ path: { item_id: item?.id ?? 0 } }),
    enabled: !!item && catalogBrowsing.enabled,
  }));
  let detail = $derived(catalog?.detail);
  let catalogEntry = $derived(catalog?.entry);
  let catalogPoster = $derived(catalog ? catalog.entry[catalog.posterField] : null);
  let catalogTones = $derived(
    catalogEntry ? catalogStatus({ ...catalogEntry, poster_url: catalogPoster }) : null,
  );
  let artTarget = $derived(item ?? summary);
  let subject = $derived(artTarget ?? preview ?? catalogEntry ?? null);
  let artType = $derived(viewArtType(view));
  const seasonsQuery = createSeasonsQuery(() => item);
  // Copies come lead first; one no server lists has none to open.
  const serverLinks = createServerLinks("item", () => item?.copies ?? []);
  let seasons = $derived(seasonsQuery.data ?? []);
  let drillSeason = $derived(
    view.drillSeasonNum === null ? null : { season_num: view.drillSeasonNum },
  );
  /** Whether a season is the one drilled into, or any season while none is. */
  function inDrill(seasonNum: number) {
    return view.drillSeasonNum === null || view.drillSeasonNum === seasonNum;
  }
  /**
   * Which art tabs hold something to remove: a selection, or a library title's
   * local file. On a drilled season, only that season's poster counts.
   */
  // A library selection is a link or an upload; a catalog entry's is always a link.
  let savedArt = $derived(
    catalogEntry
      ? {
          poster: !!catalogPoster,
          background: !!catalogEntry.background_url,
          seasons: (catalogEntry.seasons ?? []).some(
            (season) => inDrill(season.season_num) && !!season.poster_url,
          ),
        }
      : {
          poster: !!item && holdsSomething(item.assets.poster),
          background: !!item && holdsSomething(item.assets.background),
          seasons: seasons.some(
            (season) => inDrill(season.season_num) && holdsSomething(season.poster),
          ),
        },
  );

  let artStatuses = $derived(
    Object.fromEntries(
      ART_TABS.map((tab) => {
        const status = artTarget ? tab.status(artTarget) : "missing";
        return [
          tab.key,
          catalogTones?.[tab.key] ??
            (status &&
              statusTone(
                status,
                !!artTarget && downloadState.isDownloadingType(artTarget.id, "art", tab.artType),
              )),
        ];
      }),
    ),
  );

  // A choice being fetched shows its preview until the item shows the file.
  let backgroundUrl = $derived(
    artTarget
      ? (artPreviewState.previewFor(artTarget, "background") ??
          itemArtDisplayUrl(artTarget, "background"))
      : catalogEntry
        ? detail &&
          (catalogLocalArtUrl(detail, catalogEntry.background_url, "background") ??
            catalogEntry.background_url)
        : (preview?.background_url ?? null),
  );
  let posterUrl = $derived(
    artTarget
      ? (artPreviewState.previewFor(artTarget, "poster") ?? itemArtDisplayUrl(artTarget, "poster"))
      : catalogEntry
        ? ((detail && catalogLocalArtUrl(detail, catalogPoster, "poster")) ?? catalogPoster)
        : preview
          ? remotePosterUrl(preview)
          : null,
  );
  let subjectKey = $derived(
    detail
      ? `catalog:${detail.entry.media_type}:${detail.entry_key}`
      : artTarget
        ? `item:${artTarget.id}`
        : preview
          ? `tmdb:${preview.media_type}:${preview.tmdb_id}`
          : null,
  );

  function selectView(next: ItemView) {
    if (catalog) goToCatalogEntry(catalog.target, next);
    else {
      // A summary names the title while its full record loads.
      const title = artTarget ?? preview;
      if (title) goToItemView(title, next);
    }
  }

  async function clearArt(tab: ArtSubTab | "all") {
    if (catalog) void catalog.draft.save(clearedFields(catalog, tab));
    else if (tab === "all") await actions.clearAllArt();
    else {
      const season =
        tab === "seasons" && seasons.find((each) => each.season_num === view.drillSeasonNum);
      await actions.clearArt(tab, season ? season.id : null);
    }
  }

  /** The fields of a catalog entry to save when its art of *tab* is cleared. */
  function clearedFields(
    { posterField, entry }: NonNullable<typeof catalog>,
    tab: ArtSubTab | "all",
  ) {
    const poster = { [posterField]: null };
    switch (tab) {
      case "poster": {
        return poster;
      }
      case "background": {
        return { background_url: null };
      }
      case "seasons": {
        const kept = entry.seasons?.filter((season) => season.season_num !== view.drillSeasonNum);
        return { seasons: view.drillSeasonNum === null ? [] : (kept ?? []) };
      }
      case "all": {
        const isShow = entry.media_type === "show";
        return { ...poster, background_url: null, ...(isShow && { seasons: [] }) };
      }
    }
  }

  function openLibrary() {
    if (!detail || !catalogEntry) return;
    if (detail.library_item_id && catalogEntry.media_type !== "collection") {
      void goToItem({
        id: detail.library_item_id,
        title: catalogEntry.title,
        media_type: catalogEntry.media_type,
      });
    } else if (detail.library_collection_id) {
      goToCollection({
        id: detail.library_collection_id,
        title: catalogEntry.title,
      });
    }
  }
</script>

<DetailPanelBase
  isEmpty={!subject}
  {subjectKey}
  recordActions={item || catalog ? recordActions : undefined}
  {backgroundUrl}
  posterHref={serverLinks.lead?.href ?? null}
  posterLinkTitle={serverLinks.lead ? serverLinkTitle(serverLinks.lead.serverId) : null}
  emptyMessage={emptyMessage ??
    `Select a ${
      uiState.sidebarMode === "collections"
        ? "collection"
        : uiState.sidebarTab === "movie"
          ? "movie"
          : "show"
    } from the sidebar`}
  {posterUrl}
  title={subject?.title ?? ""}
>
  {#snippet emptyIcon()}
    {const Icon = $derived(
      MEDIA_ICONS[uiState.sidebarMode === "collections" ? "collection" : uiState.sidebarTab],
    )}
    <Icon size={64} />
  {/snippet}

  {#snippet posterIcon()}
    {const Icon = $derived(MEDIA_ICONS[subject?.media_type ?? "collection"])}
    <Icon size={48} />
  {/snippet}

  {#snippet meta()}
    {#if subject?.year}
      <span>{subject.year}</span>
    {/if}
    {#if detail?.draft}<span class="badge badge-warning">Draft</span>{/if}
  {/snippet}

  {#snippet badges()}
    <ServerLinkBadges links={serverLinks.others} />
    <ExternalLinkBadges {subject} mode={view.mode} {artType} season={drillSeason} />
    {#if item?.catalog_entry_key && catalogBrowsing.browsable}
      {const entryKey = $derived(item.catalog_entry_key)}
      <IdBadge
        title="Open in OvertureDB"
        icon="/brand/overturedb-logo.svg"
        alt="OvertureDB"
        onselect={() =>
          goToCatalogEntry({ media_type: item.media_type, entry_key: entryKey }, view)}
      />
    {/if}
    {#if detail?.library_item_id ?? detail?.library_collection_id}
      <IdBadge
        title="Open in library"
        icon="/brand/overture-logo.svg"
        alt="Open in library"
        onselect={openLibrary}
      />
    {/if}
    {#if item?.tmdb_collection_id}
      <CollectionBadge
        tmdbId={item.tmdb_collection_id}
        libraryCollectionId={item.library_collection_id}
        catalogEnabled={catalogBrowsing.enabled}
      />
    {/if}
    <ContributeIssueLink issue={detail ? detail.draft_issue : item ? itemIssue.data : null} />
    {#if detail?.draft}<button
        type="button"
        class="btn btn-ghost btn-sm"
        disabled={catalog?.draft.busy}
        onclick={async () => catalog?.draft.discard()}>Discard draft</button
      >{/if}
  {/snippet}

  {#snippet tabs()}
    <AssetModeTabs
      mode={view.mode}
      artStatus={catalogTones?.art ??
        statusTone(
          artTarget?.art_status ?? "missing",
          !!artTarget && downloadState.isDownloadingType(artTarget.id, "art"),
        )}
      themeStatus={catalogTones?.theme ??
        statusTone(
          artTarget?.assets.theme.status ?? "missing",
          !!artTarget && downloadState.isDownloadingType(artTarget.id, "theme"),
        )}
      onart={() => selectView({ mode: "art", artSubTab: "poster", drillSeasonNum: null })}
      onthemes={() => selectView({ mode: "themes", artSubTab: "poster", drillSeasonNum: null })}
      onclearart={Object.values(savedArt).some(Boolean) ? async () => clearArt("all") : null}
      oncleartheme={catalogEntry?.youtube_id_overturedb
        ? () => {
            void catalog?.draft.save({ youtube_id_overturedb: null });
          }
        : item && holdsSomething(item.assets.theme)
          ? () => void actions.clearTheme()
          : null}
      artBusy={!!catalog?.draft.busy || actions.clearingArt}
      themeBusy={!!catalog?.draft.busy || actions.themeBusy}
    />
  {/snippet}

  {#snippet subtabs()}
    <ArtCategoryTabs
      active={view.mode === "art" ? view.artSubTab : null}
      seasons={subject?.media_type === "show"}
      statuses={artStatuses}
      notes={item
        ? {
            poster: deliveryNote(item.assets.poster, serverTitle),
            background: deliveryNote(item.assets.background, serverTitle),
          }
        : {}}
      clearable={savedArt}
      clearDisabled={catalog?.draft.busy || actions.clearingArt}
      clearSeason={view.mode === "art" && view.drillSeasonNum !== null}
      onselect={(tab) => selectView({ mode: "art", artSubTab: tab, drillSeasonNum: null })}
      onclear={clearArt}
    />
  {/snippet}

  {#snippet subtabActions()}<PasteArtButton /><UploadArtButton />{/snippet}

  {#snippet content()}
    {#if view.mode === "art"}
      {#if view.artSubTab === "seasons" && view.drillSeasonNum === null}
        <SeasonGrid {item} {preview} {catalog} />
      {:else}
        <ArtPanel {item} {preview} {catalog} {artType} drillSeasonNum={view.drillSeasonNum} />
      {/if}
    {:else}
      {#key subjectKey}
        <ThemePanel {item} {preview} {catalog} />
      {/key}
    {/if}
    {#if members}{@render members()}{/if}
  {/snippet}
</DetailPanelBase>

{#snippet recordActions()}
  {#if item}
    <DetailRecordActions
      monitored={item.monitored}
      monitoring={actions.monitoring}
      deleting={actions.deleting}
      deleteLabel="Delete item from database"
      ontoggle={() => void actions.toggleMonitored()}
      ondelete={() => void actions.delete()}
    />
  {:else if catalog}
    <button
      type="button"
      class="tab-item"
      onclick={() => uiState.openPopupByName("database")}
      title="Open database record"
    >
      <Database size={16} />
    </button>
  {/if}
{/snippet}
