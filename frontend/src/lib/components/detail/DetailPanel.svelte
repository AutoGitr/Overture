<script lang="ts">
  import { createQuery } from "@tanstack/svelte-query";
  import type { Snippet } from "svelte";
  import { getCatalogItemIssueOptions } from "../../../generated/rest/@tanstack/svelte-query.gen";
  import type { ArtType } from "../../../generated/rest/types.gen";
  import type { CatalogContext } from "../../features/catalogDraft";
  import { subjectKey, subjectRecord, type DetailSubject } from "../../features/detailSubject";
  import { createSeasonsQuery, createServerLinks } from "../../rest/queries";
  import { goToCatalogEntry, goToCollection, goToItem } from "../../router/routes";
  import { downloadState } from "../../stores/downloadState.svelte";
  import { settingsState } from "../../stores/settingsState.svelte";
  import { catalogLocalArtUrl, itemArtDisplayUrl, remotePosterUrl } from "../../rest/artDisplay";
  import { artSlot, slotArtType, slotSeason, type Slot } from "../../utils/artTypes";
  import { MEDIA_ICONS } from "../../utils/mediaIcons";
  import { CatalogBrowsing } from "../../features/catalog/catalogBrowsing.svelte";
  import { ItemRecordActions } from "../../features/itemRecordActions.svelte";
  import { catalogStatus, statusTone } from "../../utils/sidebar/sidebarShared";
  import { deliveryNote, holdsSomething } from "../../utils/artwork/assetDeliveries";
  import CollectionBadge from "./CollectionBadge.svelte";
  import ContributeIssueLink from "./ContributeIssueLink.svelte";
  import ArtPanel from "../artwork/ArtPanel.svelte";
  import ArtCategoryTabs, { ART_TABS, SHOW_ART_TABS } from "../artwork/ArtCategoryTabs.svelte";
  import DatabaseRecordButton from "./DatabaseRecordButton.svelte";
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
    subject,
    view,
    members,
  }: {
    subject: DetailSubject;
    view: Slot;
    /** The titles of a catalog collection. */
    members?: Snippet;
  } = $props();

  let key = $derived(subjectKey(subject));
  let record = $derived(subjectRecord(subject));
  let item = $derived(subject.kind === "item" ? subject.item : null);
  /** The stored title, known by its summary before its full record. */
  let stored = $derived(subject.kind === "item" ? subject.shown : null);
  let catalog = $derived(subject.kind === "catalog" ? subject.catalog : null);

  /** Open another slot of the subject. */
  function onopen(slot: Slot) {
    if (subject.kind === "catalog") goToCatalogEntry(subject.catalog.target, slot);
    else void goToItem(subject.kind === "item" ? subject.shown : subject.preview, slot);
  }

  const catalogBrowsing = new CatalogBrowsing();

  const actions = new ItemRecordActions(() => item);
  const itemIssue = createQuery(() => ({
    ...getCatalogItemIssueOptions({ path: { item_id: item?.id ?? 0 } }),
    enabled: !!item && catalogBrowsing.enabled,
  }));
  let detail = $derived(catalog?.detail);
  let catalogEntry = $derived(catalog?.entry);
  let catalogPoster = $derived(catalog?.entry[catalog.posterField] ?? null);
  let catalogTones = $derived(
    catalogEntry ? catalogStatus({ ...catalogEntry, poster_url: catalogPoster }) : null,
  );
  let listedSeasons = $derived(catalogEntry?.seasons ?? []);
  const seasonsQuery = createSeasonsQuery(() => item);
  // Copies come lead first; one no server lists has none to open.
  const serverLinks = createServerLinks("item", () => item?.copies ?? []);
  let seasons = $derived(seasonsQuery.data ?? []);
  let drillSeason = $derived(slotSeason(view));
  /** Whether a season is the one drilled into, or any season while none is. */
  function inDrill(seasonNum: number) {
    return drillSeason === null || drillSeason === seasonNum;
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
          season_poster: listedSeasons.some(
            (season) => inDrill(season.season_num) && !!season.poster_url,
          ),
        }
      : {
          poster: !!item && holdsSomething(item.assets.poster),
          background: !!item && holdsSomething(item.assets.background),
          season_poster: seasons.some(
            (season) => inDrill(season.season_num) && holdsSomething(season.poster),
          ),
        },
  );

  let artStatuses = $derived(
    Object.fromEntries(
      SHOW_ART_TABS.map((tab) => {
        const status = stored ? tab.status(stored) : "missing";
        return [
          tab.artType,
          catalogTones?.[tab.artType] ??
            (status &&
              statusTone(status, !!stored && downloadState.isDownloading(stored.id, tab.artType))),
        ];
      }),
    ),
  );

  let images = $derived.by((): Record<"poster" | "background", string | null> => {
    if (subject.kind === "tmdb") {
      const { preview } = subject;
      return { poster: remotePosterUrl(preview), background: preview.background_url };
    }
    if (subject.kind === "catalog") {
      const { detail: held, entry } = subject.catalog;
      const local = (url: string | null, artType: "poster" | "background") =>
        catalogLocalArtUrl(held, url, artType) ?? url;
      return {
        poster: local(catalogPoster, "poster"),
        background: local(entry.background_url, "background"),
      };
    }
    // A choice being fetched shows its preview until the item shows the file.
    const { shown } = subject;
    const image = (artType: "poster" | "background") =>
      downloadState.previewFor(shown.id, artType) ?? itemArtDisplayUrl(shown, artType);
    return { poster: image("poster"), background: image("background") };
  });

  async function clearArt(artType: ArtType | "all") {
    if (catalog) void catalog.draft.save(clearedFields(catalog, artType));
    else if (artType === "all") await actions.clearArt("art");
    else {
      const season =
        artType === "season_poster" && seasons.find((each) => each.season_num === drillSeason);
      await actions.clearArt(artType, season ? season.id : null);
    }
  }

  /** The fields of a catalog entry to save when its art of *artType* is cleared. */
  function clearedFields({ posterField, entry }: CatalogContext, artType: ArtType | "all") {
    const poster = { [posterField]: null };
    switch (artType) {
      case "poster": {
        return poster;
      }
      case "background": {
        return { background_url: null };
      }
      case "season_poster": {
        return { seasons: listedSeasons.filter((season) => !inDrill(season.season_num)) };
      }
      case "all": {
        const isShow = entry.media_type === "show";
        return { ...poster, background_url: null, ...(isShow && { seasons: [] }) };
      }
    }
  }

  /** Opens what the library holds of a catalog entry, if it holds it. */
  let openLibrary = $derived.by(() => {
    if (!catalog) return null;
    const { title, media_type } = catalog.entry;
    const { library_collection_id: collectionId, library_item_id: itemId } = catalog.detail;
    if (media_type === "collection") {
      return collectionId ? () => goToCollection({ id: collectionId, title }) : null;
    }
    return itemId ? () => void goToItem({ id: itemId, title, media_type }) : null;
  });
</script>

<DetailPanelBase
  subjectKey={key}
  recordActions={item || catalog ? recordActions : undefined}
  backgroundUrl={images.background}
  posterHref={serverLinks.lead?.href ?? null}
  posterLinkTitle={serverLinks.lead ? serverLinkTitle(serverLinks.lead.serverId) : null}
  posterUrl={images.poster}
  title={record.title}
>
  {#snippet posterIcon()}
    {const Icon = $derived(MEDIA_ICONS[record.media_type])}
    <Icon size={48} />
  {/snippet}

  {#snippet meta()}
    {#if record.year}
      <span>{record.year}</span>
    {/if}
    {#if detail?.draft}<span class="badge" data-tone="warning">Draft</span>{/if}
  {/snippet}

  {#snippet badges()}
    <ServerLinkBadges links={serverLinks.others} />
    <ExternalLinkBadges subject={record} {view} />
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
    {#if openLibrary}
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
      {view}
      artStatus={catalogTones?.art ??
        statusTone(
          stored?.art_status ?? "missing",
          !!stored && downloadState.isDownloading(stored.id, "art"),
        )}
      themeStatus={catalogTones?.theme ??
        statusTone(
          stored?.assets.theme.status ?? "missing",
          !!stored && downloadState.isDownloading(stored.id, "theme"),
        )}
      onselect={onopen}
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
      tabs={record.media_type === "show" ? SHOW_ART_TABS : ART_TABS}
      active={view === "theme" ? null : slotArtType(view)}
      statuses={artStatuses}
      notes={item
        ? {
            poster: deliveryNote(item.assets.poster, serverTitle),
            background: deliveryNote(item.assets.background, serverTitle),
          }
        : {}}
      clearable={savedArt}
      clearDisabled={catalog?.draft.busy || actions.clearingArt}
      clearSeason={drillSeason !== null}
      onselect={(artType) => onopen(artSlot(artType))}
      onclear={clearArt}
    />
  {/snippet}

  {#snippet subtabActions()}<PasteArtButton /><UploadArtButton />{/snippet}

  {#snippet content()}
    {#if view === "theme"}
      {#key key}
        <ThemePanel {subject} />
      {/key}
    {:else if view === "seasons"}
      <SeasonGrid {subject} {onopen} />
    {:else}
      <ArtPanel {subject} {view} {onopen} />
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
  {:else}
    <DatabaseRecordButton />
  {/if}
{/snippet}
