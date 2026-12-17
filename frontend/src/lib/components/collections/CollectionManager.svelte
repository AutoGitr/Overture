<script lang="ts">
  import { settingsState } from "../../stores/settingsState.svelte";
  import { MEDIA_ICONS } from "../../utils/mediaIcons";
  import Settings from "@lucide/svelte/icons/settings";
  import Unlink from "@lucide/svelte/icons/unlink";
  import Download from "@lucide/svelte/icons/download";
  import type {
    CollectionDetail,
    CollectionRead,
    MediaItemSummary,
    LibrarySectionRead,
    TmdbCollectionResponse,
  } from "../../../generated/rest/types.gen";
  import { createQuery } from "@tanstack/svelte-query";
  import { untrack } from "svelte";
  import {
    getCatalogCollectionIssueOptions,
    getPresetIssueOptions,
  } from "../../../generated/rest/@tanstack/svelte-query.gen";
  import ContributeIssueLink from "../detail/ContributeIssueLink.svelte";
  import { CollectionDraft } from "../../features/collections/collectionDraft.svelte";
  import { CollectionEditor } from "../../features/collections/collectionEditor.svelte";
  import { CollectionActions } from "../../features/collections/collectionActions.svelte";
  import { CollectionExport } from "../../features/collections/collectionExport.svelte";
  import {
    goToCatalogEntry,
    goToCollectionView,
    groupHref,
    routedCollectionView,
    routedCollectionArtType,
  } from "../../router/routes";
  import { present } from "../../utils/present";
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
  import { configureSections, setSectionView } from "../../stores/sectionState.svelte";

  const serverTitle = (serverId: number) => settingsState.serverTitle(serverId);

  let {
    collection,
    detail,
    libraryItems,
    groups,
    libraries,
    seed = null,
  }: {
    /** The collection shown, null while creating one; the sidebar's row until `detail` loads. */
    collection: CollectionRead | null;
    /** Its rule, members and themes, null while they load. */
    detail: CollectionDetail | null;
    seed?: TmdbCollectionResponse | null;
    libraryItems: MediaItemSummary[];
    groups: string[];
    libraries: LibrarySectionRead[];
  } = $props();
  setSectionView(configureSections());
  /** What every part shown only for a saved collection reads. */
  let saved = $derived(present(collection, "The saved collection"));
  // Copies come lead first; a withheld collection has none to open.
  const serverLinks = createServerLinks("collection", () => saved.copies);

  // The page remounts this when adopting or orphaning changes whether Overture manages it.
  const unmanaged = untrack(() => !!collection && !collection.managed);
  const editor = unmanaged
    ? null
    : untrack(() => collection)
      ? new CollectionEditor(
          () => saved,
          () => detail,
          () => libraries,
        )
      : new CollectionDraft(
          () => libraries,
          () => seed,
        );
  const managed =
    editor instanceof CollectionEditor
      ? { editor, actions: new CollectionActions(() => saved) }
      : null;
  /** What edits and acts on a managed collection, for the parts shown only for one. */
  const manager = () => present(managed, "The managed collection");
  const exporter = new CollectionExport();
  let view = $derived(routedCollectionView());
  let artType = $derived(routedCollectionArtType());
  let managing = $derived(!!editor && (editor.creating || view === "configure"));
  /** The configure form shows: a new collection, or a saved one once its details load. */
  let configuring = $derived(managing && (editor instanceof CollectionDraft || !!detail));
  /** Until its details say which servers keep its theme, the configured servers decide. */
  let themeUnavailable = $derived(
    detail ? detail.theme_unavailable : settingsState.current.collection_themes_unavailable,
  );
  const catalog = new CatalogBrowsing();
  const collectionIssue = createQuery(() => ({
    ...getCatalogCollectionIssueOptions({ path: { collection_id: collection?.id ?? 0 } }),
    enabled: !!collection?.tmdb_collection_id && catalog.enabled && view !== "configure",
  }));
  // Configuring, what is contributed is the collection itself, as a preset.
  const presetIssue = createQuery(() => ({
    ...getPresetIssueOptions({ query: { collection_id: collection?.id ?? 0 } }),
    enabled: !!collection?.managed && view === "configure",
  }));
  const panelId = $props.id();
  const formId = `${panelId}-configure`;
</script>

<DetailPanelBase
  subjectKey="collection:{collection?.id}"
  title={collection?.title ?? "New collection"}
  summary={collection?.summary}
  posterUrl={collectionArtDisplayUrl(collection, "poster")}
  showPoster={!!collection}
  backgroundUrl={collectionArtDisplayUrl(collection, "background")}
  posterHref={serverLinks.lead?.href ?? null}
  posterLinkTitle={serverLinks.lead ? serverLinkTitle(serverLinks.lead.serverId) : null}
  tabs={collection && managed ? tabs : undefined}
  footer={configuring ? saveBar : undefined}
>
  {#snippet posterIcon()}<MEDIA_ICONS.collection size={48} />{/snippet}
  {#snippet meta()}
    {#if collection}
      <span>{collection.child_count} items</span>
      {#if collection.kind === "smart"}
        <span class="badge badge-accent">Smart</span>
      {/if}
      {#if collection.generated_value !== null && collection.collection_group}
        <a
          class="badge badge-muted set-link"
          href={groupHref(collection.collection_group)}
          title="Created and kept up to date by its group's set; open the group"
          >Set: {collection.collection_group}</a
        >
      {/if}
      {#if collection.withheld}
        <span class="badge badge-warning" title="Saved in Overture only">Not on server</span>
      {/if}
      {#if collection.unsynced}
        <span class="badge badge-warning" title="Saved changes the server does not have yet"
          >Unsynced</span
        >
      {/if}
    {/if}
  {/snippet}
  {#snippet badges()}
    {#if collection}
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
        mode={view === "themes" ? "themes" : "art"}
        artType={view === "art" ? artType : "poster"}
        season={null}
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
    {/if}
  {/snippet}
  {#snippet recordActions()}
    {const { editor: held, actions: does } = manager()}
    <DetailRecordActions
      monitored={saved.monitored}
      monitoring={does.monitoring}
      deleting={held.busy || does.uploading}
      deleteLabel="Delete collection"
      deleteBlocker={held.deleteBlocker}
      ontoggle={() => void does.toggleMonitored()}
      ondelete={() => void held.delete()}
    >
      {#snippet beforeDelete()}
        <button
          type="button"
          class="tab-item"
          title="Export the collection as a file"
          aria-label="Export collection"
          disabled={exporter.busy}
          onclick={() => void exporter.run({ collection_ids: [saved.id] }, saved.title)}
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
    {const { actions } = manager()}
    <ArtCategoryTabs
      tabs={ART_TABS}
      active={view === "art" ? artType : null}
      statuses={{
        poster: statusTone(saved.assets.poster.status, actions.clearingArt),
        background: statusTone(saved.assets.background.status, actions.clearingArt),
      }}
      notes={{
        poster: deliveryNote(saved.assets.poster, serverTitle),
        background: deliveryNote(saved.assets.background, serverTitle),
      }}
      clearable={{
        poster: !!(saved.assets.poster.source || saved.server_poster_version),
        background: !!(saved.assets.background.source || saved.server_background_version),
      }}
      clearDisabled={actions.clearingArt}
      onclear={(tab) => void actions.clearArt(tab)}
      onselect={(tab) => goToCollectionView(saved, "art", tab)}
    />
  {/snippet}
  {#snippet sectionLinks()}
    {#if detail && managed}<ConfigureNavigation
        {formId}
        configuring={managing}
        onopen={(target) => goToCollectionView(detail, "configure", "poster", target)}
      />{/if}
  {/snippet}
  {#snippet subtabActions()}{#if managed && view === "art"}<PasteArtButton /><UploadArtButton
      />{/if}{/snippet}
  {#snippet content()}
    {#if collection && !editor}
      <CollectionAdopt {collection} {groups} />
    {:else if managing && editor}
      {#if configuring}
        <CollectionConfigure
          collection={detail}
          {editor}
          {libraryItems}
          {groups}
          {formId}
          {libraries}
        />
      {/if}
    {:else if detail && managed && view === "themes"}
      <CollectionThemePanel collection={detail} actions={managed.actions} />
    {:else if collection && view === "art"}
      {#key `${collection.id}-${artType}`}
        <ArtSlotPanel
          slot={{
            kind: "collection",
            artType,
            collectionId: collection.id,
            tmdbId: collection.tmdb_collection_id,
            contributedStyle: collection.contributed_style,
          }}
          item={null}
        />
      {/key}
    {/if}
  {/snippet}
</DetailPanelBase>

{#snippet saveBar()}
  <CollectionSaveBar editor={present(editor, "The collection's editor")} {formId} />
{/snippet}

{#snippet tabs()}
  {const { actions } = manager()}
  <StatusTab
    icon={Settings}
    label="Configure"
    active={managing}
    onselect={() => goToCollectionView(saved, "configure")}
  />
  <AssetModeTabs
    mode={view}
    artStatus={statusTone(saved.art_status, actions.clearingArt)}
    themeStatus={themeUnavailable ? null : statusTone(saved.assets.theme.status, actions.themeBusy)}
    onart={() => goToCollectionView(saved, "art", artType)}
    onthemes={() => goToCollectionView(saved, "themes")}
    onclearart={saved.assets.poster.source ||
    saved.assets.background.source ||
    saved.server_poster_version ||
    saved.server_background_version
      ? () => void actions.clearArt("all")
      : null}
    oncleartheme={!themeUnavailable && holdsSomething(saved.assets.theme)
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
