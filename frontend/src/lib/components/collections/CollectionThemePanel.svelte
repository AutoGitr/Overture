<script lang="ts">
  import LoaderCircle from "@lucide/svelte/icons/loader-circle";
  import type { CollectionDetail } from "../../../generated/rest/types.gen";
  import { isDelivered } from "../../utils/artwork/assetDeliveries";
  import type { CollectionActions } from "../../features/collections/collectionActions.svelte";
  import { buildCollectionThemeSearchQuery } from "../../utils/themes/themeSearch";
  import ThemeSearch from "../themes/ThemeSearch.svelte";

  let {
    collection: coll,
    actions,
  }: {
    collection: CollectionDetail;
    actions: CollectionActions;
  } = $props();
</script>

{#if coll.theme_unavailable}
  <p class="text-muted">{coll.theme_unavailable}</p>
{:else}
  <div class="theme-panel">
    {#if actions.activeThemeJob}
      <div class="theme-status">
        <div class="theme-status-info">
          <LoaderCircle size={16} class="animate-spin text-accent" />
          <span>Theme job running: {actions.uploadProgressLabel}</span>
        </div>
      </div>
    {/if}

    {#key coll.id}
      <ThemeSearch
        label="Search collection themes"
        initialQuery={buildCollectionThemeSearchQuery(coll.title)}
        candidates={{
          title: coll.title,
          theme: coll.assets.theme,
          overturedb: coll.youtube_id_overturedb,
          themerrdb: coll.youtube_id_themerrdb,
        }}
        busyVideoId={actions.uploadingVideoId}
        busy={actions.uploading}
        onselect={async (videoId) => actions.selectTheme(videoId)}
        selectLabel={(video) =>
          video.sources.includes("current")
            ? isDelivered(coll.assets.theme)
              ? "Assigned"
              : "Requeue"
            : "Select"}
      />
    {/key}
  </div>
{/if}

<style>
  .theme-panel {
    display: flex;
    flex-direction: column;
    gap: var(--space-4);
  }

  .theme-status {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--space-3);
    padding: var(--space-3) var(--space-4);
    background: var(--bg-secondary);
    border-radius: var(--radius-md);
  }

  .theme-status-info {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    min-width: 0;
    font-size: var(--text-sm);
  }
</style>
