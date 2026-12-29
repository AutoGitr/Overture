<script lang="ts">
  import { settingsState } from "../../stores/settingsState.svelte";
  import { MEDIA_ICONS } from "../../utils/mediaIcons";
  import Settings from "@lucide/svelte/icons/settings";
  import Unlink from "@lucide/svelte/icons/unlink";
  import Download from "@lucide/svelte/icons/download";
  import type {
    ArtType,
    CollectionDetail,
    CollectionRead,
    MediaItemSummary,
    LibrarySectionRead,
  } from "../../../generated/rest/types.gen";
  import { createQuery } from "@tanstack/svelte-query";
  import { untrack } from "svelte";
  import {
    getCatalogCollectionIssueOptions,
    getPresetIssueOptions,
  } from "../../../generated/rest/@tanstack/svelte-query.gen";
  import ContributeIssueLink from "../detail/ContributeIssueLink.svelte";
  import { CollectionEditor } from "../../features/collections/collectionEditor.svelte";
  import { CollectionActions } from "../../features/collections/collectionActions.svelte";
  import { CollectionExport } from "../../features/collections/collectionExport.svelte";
  import {
    goToCatalogEntry,
    goToCollection,
    groupHref,
    routedCollectionView,
  } from "../../router/routes";
  import { present } from "../../utils/present";
  import { serverStandings } from "../../utils/collections/copyStandings";
  import { statusTone } from "../../utils/sidebar/sidebarShared";
  import { deliveryNote, holdsSomething } from "../../utils/artwork/assetDeliveries";
  import CollectionThemePanel from "./CollectionThemePanel.svelte";
  import ConfigureNavigation from "./ConfigureNavigation.svelte";
  import CollectionConfigure from "./CollectionConfigure.svelte";
  import CollectionSaveBar from "./CollectionSaveBar.svelte";
  import CollectionAdopt from "./CollectionAdopt.svelte";
  import ArtSlotPanel from "../artwork/ArtSlotPanel.svelte";
  import ArtCategoryTabs, { ART_TABS } from "../artwork/ArtCategoryTabs.svelte";
  import PasteArtButton from "../artwork/PasteArtButton.svelte";
  import UploadArtButton from "../artwork/UploadArtButton.svelte";
  import DetailPanelBase from "../detail/DetailPanelBase.svelte";
  import DetailRecordActions from "../detail/DetailRecordActions.svelte";
  import ExternalLinkBadges from "../detail/ExternalLinkBadges.svelte";
  import ServerLinkBadges, { serverLinkTitle } from "../detail/ServerLinkBadges.svelte";
  import IdBadge from "../ui/IdBadge.svelte";
  import StatusTab from "../ui/StatusTab.svelte";
  import AssetModeTabs from "../detail/AssetModeTabs.svelte";
  import { collectionArtDisplayUrl } from "../../rest/artDisplay";
  import { CatalogBrowsing } from "../../features/catalog/catalogBrowsing.svelte";
  import { createServerLinks } from "../../rest/queries";
  import { collectionKey } from "../../features/advanceRecords";
  import { configureSections, setSectionView } from "../../stores/sectionState.svelte";

  const serverTitle = (serverId: number) => settingsState.serverTitle(serverId);

  let {
    collection,
    detail,
    libraryItems,
    groups,
    libraries,
  }: {
    /** The sidebar's row until `detail` loads. */
    collection: CollectionRead;
    /** Its rule, members and themes, null while they load. */
    detail: CollectionDetail | null;
    libraryItems: MediaItemSummary[];
    groups: string[];
    libraries: LibrarySectionRead[];
  } = $props();
  setSectionView(configureSections());
  // Copies come lead first; a server that holds none has nothing to open.
  const serverLinks = createServerLinks("collection", () => collection.copies);

  // The page remounts this when adopting or orphaning changes whether Overture manages it.
  const editor = untrack(() => collection.managed)
    ? new CollectionEditor(
        () => collection,
        () => detail,
        () => libraries,
      )
    : null;
  const actions = new CollectionActions(() => collection);
  const exporter = new CollectionExport();
  let view = $derived(routedCollectionView());
  let artType: ArtType = $derived(view === "background" ? "background" : "poster");
  let onArt = $derived(view !== "configure" && view !== "theme");
  let managing = $derived(!!editor && view === "configure");
  /** Until its details say which servers keep its theme, the configured servers decide. */
  let themeUnavailable = $derived(
    detail ? detail.theme_unavailable : settingsState.current.collection_themes_unavailable,
  );
  const catalog = new CatalogBrowsing();
  const collectionIssue = createQuery(() => ({
    ...getCatalogCollectionIssueOptions({ path: { collection_id: collection.id } }),
    enabled: !!collection.tmdb_collection_id && catalog.enabled && view !== "configure",
  }));
  // Configuring, what is contributed is the collection itself, as a preset.
  const presetIssue = createQuery(() => ({
    ...getPresetIssueOptions({ query: { collection_id: collection.id } }),
    enabled: collection.managed && view === "configure",
  }));
  const panelId = $props.id();
  const formId = `${panelId}-configure`;
</script>

<DetailPanelBase
  subjectKey={collectionKey(collection.id)}
  title={collection.title}
  posterUrl={collectionArtDisplayUrl(collection, "poster")}
  backgroundUrl={collectionArtDisplayUrl(collection, "background")}
  posterHref={serverLinks.lead?.href ?? null}
  posterLinkTitle={serverLinks.lead ? serverLinkTitle(serverLinks.lead.serverId) : null}
  tabs={editor ? tabs : undefined}
  footer={managing && detail ? saveBar : undefined}
>
  {#snippet posterIcon()}<MEDIA_ICONS.collection size={48} />{/snippet}
  {#snippet meta()}
    <span>{collection.child_count} items</span>
    {#if collection.kind === "smart"}
      <span class="badge" data-tone="accent">Smart</span>
    {/if}
    {#if collection.generated_value !== null && collection.collection_group}
      <a
        class="badge set-link"
        data-tone="muted"
        href={groupHref(collection.collection_group)}
        title="Created and kept up to date by its group's set; open the group"
        >Set: {collection.collection_group}</a
      >
    {/if}
    {#if collection.withheld}
      <span class="badge" data-tone="warning" title="Saved in Overture only">Not on server</span>
    {/if}
    {#each serverStandings(collection.copies) as standing (standing.serverId)}
      <span class="badge" data-tone={standing.behind ? "warning" : "muted"} title={standing.reason}
        >{serverTitle(standing.serverId)}
        {standing.behind ? "unsynced" : "not confirmed"}</span
      >
    {/each}
  {/snippet}
  {#snippet badges()}
    <ServerLinkBadges links={serverLinks.others} />
    <ExternalLinkBadges
      subject={{
        title: collection.title,
        year: null,
        media_type: "collection",
        tmdb_id: collection.tmdb_collection_id,
        tvdb_id: null,
        imdb_id: null,
      }}
      view={onArt ? artType : "poster"}
    />
    {#if detail?.catalog_entry_key && catalog.browsable}
      {const entry_key = $derived(detail.catalog_entry_key)}
      <IdBadge
        title="Open in OvertureDB"
        icon="/brand/overturedb-logo.svg"
        alt="OvertureDB"
        onselect={() => goToCatalogEntry({ media_type: "collection", entry_key })}
      />
    {/if}
    {#if view === "configure"}
      <ContributeIssueLink
        issue={presetIssue.data}
        label="Contribute to OvertureDB as a preset on GitHub"
      />
    {:else}
      <ContributeIssueLink issue={collectionIssue.data} />
    {/if}
  {/snippet}
  {#snippet recordActions()}
    {const held = present(editor, "The managed collection's editor")}
    <DetailRecordActions
      monitored={collection.monitored}
      monitoring={actions.monitoring}
      deleting={held.busy || actions.uploading}
      deleteLabel="Delete collection"
      deleteBlocker={held.deleteBlocker}
      ontoggle={() => void actions.toggleMonitored()}
      ondelete={() => void held.delete()}
    >
      {#snippet beforeDelete()}
        <button
          type="button"
          class="tab-item"
          title="Export the collection as a file"
          aria-label="Export collection"
          disabled={exporter.busy}
          onclick={() => void exporter.run({ collection_ids: [collection.id] }, collection.title)}
        >
          <Download size={16} />
        </button>
        <button
          type="button"
          class="tab-item"
          title={held.orphanBlocker ??
            "Orphan collection: stop managing it, keeping it on the server"}
          aria-label="Orphan collection"
          disabled={held.busy || !!held.orphanBlocker}
          onclick={() => void held.orphan()}
        >
          <Unlink size={16} />
        </button>
      {/snippet}
    </DetailRecordActions>
  {/snippet}
  {#snippet subtabs()}
    <ArtCategoryTabs
      tabs={ART_TABS}
      active={onArt ? artType : null}
      statuses={{
        poster: statusTone(collection.assets.poster.status, actions.clearingArt),
        background: statusTone(collection.assets.background.status, actions.clearingArt),
      }}
      notes={{
        poster: deliveryNote(collection.assets.poster, serverTitle),
        background: deliveryNote(collection.assets.background, serverTitle),
      }}
      clearable={{
        poster: !!(collection.assets.poster.source || collection.server_poster_version),
        background: !!(collection.assets.background.source || collection.server_background_version),
      }}
      clearDisabled={actions.clearingArt}
      onclear={(tab) => void actions.clearArt(tab)}
      onselect={(tab) => goToCollection(collection, tab)}
    />
  {/snippet}
  {#snippet sectionLinks()}
    {#if detail && editor}<ConfigureNavigation
        {formId}
        configuring={managing}
        onopen={(target) => goToCollection(detail, "configure", target)}
      />{/if}
  {/snippet}
  {#snippet subtabActions()}{#if editor && onArt}<PasteArtButton /><UploadArtButton
      />{/if}{/snippet}
  {#snippet content()}
    {#if !editor}
      <CollectionAdopt {collection} {groups} />
    {:else if managing}
      {#if detail}
        <CollectionConfigure
          collection={detail}
          {editor}
          {libraryItems}
          {groups}
          {formId}
          {libraries}
        />
      {/if}
    {:else if detail && view === "theme"}
      <CollectionThemePanel collection={detail} {actions} />
    {:else if onArt}
      {#key `${collection.id}-${artType}`}
        <ArtSlotPanel
          slot={{
            kind: "collection",
            artType,
            collectionId: collection.id,
            tmdbId: collection.tmdb_collection_id,
            contributedStyle: collection.contributed_style,
          }}
        />
      {/key}
    {/if}
  {/snippet}
</DetailPanelBase>

{#snippet saveBar()}
  <CollectionSaveBar editor={present(editor, "The managed collection's editor")} {formId} />
{/snippet}

{#snippet tabs()}
  <StatusTab
    icon={Settings}
    label="Configure"
    active={managing}
    onselect={() => goToCollection(collection)}
  />
  <AssetModeTabs
    {view}
    artStatus={statusTone(collection.art_status, actions.clearingArt)}
    themeStatus={themeUnavailable
      ? null
      : statusTone(collection.assets.theme.status, actions.themeBusy)}
    onselect={(next) => goToCollection(collection, next)}
    onclearart={collection.assets.poster.source ||
    collection.assets.background.source ||
    collection.server_poster_version ||
    collection.server_background_version
      ? () => void actions.clearArt("art")
      : null}
    oncleartheme={!themeUnavailable && holdsSomething(collection.assets.theme)
      ? () => void actions.clearTheme()
      : null}
    artBusy={actions.clearingArt}
    themeBusy={actions.uploading}
  />
{/snippet}

<style>
  @media (hover: hover) {
    .set-link:hover {
      color: var(--accent-hover);
    }
  }
</style>
