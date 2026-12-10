<script lang="ts">
  import { createQuery, useQueryClient } from "@tanstack/svelte-query";
  import { Router } from "sv-router";
  import { onMount, tick, type Component } from "svelte";
  import {
    getCatalogStatusOptions,
    getSettingsOptions,
    listItemsOptions,
  } from "./generated/rest/@tanstack/svelte-query.gen";
  import { followLibrary } from "./lib/realtime/cache";
  import { realtimeTransport } from "./lib/realtime/transport";
  import type { NoticeTone } from "./lib/stores/notificationState.svelte";
  import { mediaServerState } from "./lib/stores/mediaServerState.svelte";
  import { appUpdate } from "./lib/stores/appUpdate.svelte";
  import { realtimeConnectionState } from "./lib/stores/realtimeConnectionState.svelte";
  import { uiState } from "./lib/stores/uiState.svelte";
  import { delayedFlag } from "./lib/utils/delayedFlag.svelte";
  import { errorMessage } from "./lib/utils/errors";

  import AppLoader from "./lib/components/AppLoader.svelte";
  import Header from "./lib/components/Header.svelte";
  import Notice from "./lib/components/Notice.svelte";
  import PinnedNotice from "./lib/components/PinnedNotice.svelte";
  import PopupShell from "./lib/components/PopupShell.svelte";
  import Sidebar from "./lib/components/Sidebar.svelte";

  import type { ActivePopupType } from "./lib/popups/registry";

  const queryClient = useQueryClient();

  let { onLogout }: { onLogout: () => void } = $props();

  /** The layout stays under the loader until what its first screen draws has settled. */
  let ready = $state(false);

  const moviesOptions = listItemsOptions({ query: { media_type: "movie" } });
  const showOptions = listItemsOptions({ query: { media_type: "show" } });
  const settingsOptions = getSettingsOptions();
  const catalogOptions = getCatalogStatusOptions();
  const moviesQuery = createQuery(() => moviesOptions);
  const showQuery = createQuery(() => showOptions);
  const settingsQuery = createQuery(() => settingsOptions);
  const catalogQuery = createQuery(() => catalogOptions);

  let movies = $derived(moviesQuery.data?.items ?? []);
  let shows = $derived(showQuery.data?.items ?? []);
  let activeLibrary = $derived(uiState.sidebarTab === "movie" ? moviesQuery : showQuery);
  let loadErrors = $derived(
    [
      { name: "Movies", query: moviesQuery },
      { name: "Shows", query: showQuery },
      { name: "Settings", query: settingsQuery },
      { name: "OvertureDB", query: catalogQuery },
    ].filter(({ query }) => query.isError),
  );
  let liveNotice = $derived.by((): { tone: NoticeTone; title: string; message: string } | null => {
    const { connected, error, lastSyncedAt } = realtimeConnectionState;
    if (error) {
      return {
        tone: "warning",
        title: "Live updates failed",
        message: `${error} Live data may be out of date.`,
      };
    }
    if (connected) return null;
    return lastSyncedAt === null
      ? {
          tone: "info",
          title: "Connecting to live updates",
          message: "Changes will appear shortly.",
        }
      : {
          tone: "warning",
          title: "Live connection interrupted",
          message: "Updates are being checked periodically.",
        };
  });
  // Reconnects that succeed straight away never surface a notice.
  const showLiveNotice = delayedFlag(() => liveNotice !== null);
  /** Keep a contained failure in the console, where its stack can be read. */
  function reportFailure(error: unknown) {
    console.error(error);
  }

  let popups: Record<ActivePopupType, Component> | null = null;
  let popupsLoad: Promise<Record<ActivePopupType, Component>> | null = null;
  let popupAttempt = $state(0);

  async function fetchPopups(): Promise<Record<ActivePopupType, Component>> {
    return (popupsLoad ??= import("./lib/popups/registry")
      .then(({ POPUP_COMPONENTS }) => {
        popups = POPUP_COMPONENTS;
        return POPUP_COMPONENTS;
      })
      .catch((error: unknown) => {
        popupsLoad = null;
        throw error;
      }));
  }

  async function resolvePopup(name: ActivePopupType, _attempt: number) {
    if (popups) return popups[name];
    return fetchPopups()
      .then((loaded) => loaded[name])
      .catch((error: unknown) => {
        reportFailure(error);
        throw error;
      });
  }

  async function waitForHiddenLayoutFrame(): Promise<void> {
    if (document.hidden) {
      return;
    }
    return new Promise((resolve) => {
      // A tab can become hidden between frames, suspending animation callbacks.
      const finish = () => {
        clearTimeout(timer);
        cancelAnimationFrame(frame);
        resolve();
      };
      const timer = setTimeout(finish, 100);
      let frame = requestAnimationFrame(() => {
        frame = requestAnimationFrame(finish);
      });
    });
  }

  /**
   * Reveal the layout once what its first screen draws has settled: the
   * settings, and when the sidebar lists titles the list it shows. The other
   * list and OvertureDB's status load behind it, as each page's own data does.
   */
  async function revealWhenInitialLayoutSettles(isCancelled: () => boolean): Promise<void> {
    // Query observers retain each failure so the UI can show it after startup.
    // A list restored from the saved cache draws at once; its observer refetches it.
    await Promise.allSettled([
      queryClient.query({ ...settingsOptions, staleTime: "static" }),
      ...(uiState.sidebarMode === "items"
        ? [
            queryClient.query({
              ...(uiState.sidebarTab === "movie" ? moviesOptions : showOptions),
              staleTime: "static",
            }),
          ]
        : []),
    ]);
    await tick();
    await waitForHiddenLayoutFrame();
    if (isCancelled()) {
      return;
    }

    ready = true;
    void fetchPopups().catch(() => {});
  }

  onMount(() => {
    let cancelled = false;
    void revealWhenInitialLayoutSettles(() => cancelled);
    followLibrary();
    realtimeTransport.connect();
    return () => {
      cancelled = true;
      realtimeTransport.disconnect();
    };
  });
</script>

<div class="main-layout">
  <Header {onLogout} />

  {#each loadErrors as { name, query } (name)}
    <PinnedNotice>
      <Notice
        tone="error"
        title="Couldn't load {name}"
        message={`${errorMessage(query.error, "Could not load data.")} ${
          query.data === undefined ? "Data is unavailable." : "Showing last loaded data."
        }`}
        action={{
          label: `Retry ${name}`,
          pendingLabel: "Retrying...",
          pending: query.isFetching,
          run: async () => query.refetch(),
        }}
      />
    </PinnedNotice>
  {/each}
  {#each mediaServerState.down as server (server.server_id)}
    <PinnedNotice>
      <Notice
        tone="error"
        title={server.state === "rejected"
          ? `${server.title} refused Overture`
          : `${server.title} is unreachable`}
        message={`${server.message}. Syncs, downloads and refreshes on ${server.title} fail until it answers.`}
        action={{
          label: "Check again",
          pendingLabel: "Checking...",
          pending: mediaServerState.checking,
          run: async () => mediaServerState.check(),
        }}
      />
    </PinnedNotice>
  {/each}
  {#if appUpdate.available}
    <PinnedNotice>
      <Notice
        tone="info"
        title="Overture was updated"
        message="Reload to use the new version; this page runs the one it opened with."
        action={{ label: "Reload", run: async () => appUpdate.apply() }}
      />
    </PinnedNotice>
  {/if}
  {#if liveNotice && showLiveNotice.current}
    <PinnedNotice>
      <Notice
        {...liveNotice}
        action={{
          label: "Retry live updates",
          pendingLabel: "Refreshing...",
          pending: realtimeConnectionState.refreshing,
          run: async () => realtimeTransport.retry(),
        }}
      />
    </PinnedNotice>
  {/if}

  <div class={["main-content", { "show-detail": uiState.mobileShowDetail }]}>
    <Sidebar
      {movies}
      {shows}
      totalMovies={movies.length}
      totalShows={shows.length}
      loading={activeLibrary.isPending && activeLibrary.isFetching}
      error={activeLibrary.isError && !activeLibrary.data
        ? "Library unavailable. Use Retry in the notification to reconnect."
        : ""}
    />

    <div class="detail-wrapper">
      <!-- A failure while drawing a page stays on that page, shown, rather
           than leaving the whole app unresponsive until a reload. -->
      <svelte:boundary onerror={reportFailure}>
        <Router />
        {#snippet failed(error, reset)}
          {@render failure(error, reset)}
        {/snippet}
      </svelte:boundary>
    </div>
  </div>

  {#if uiState.openPopup}
    {#key uiState.openPopup}
      {#await resolvePopup(uiState.openPopup, popupAttempt) then ActivePopup}
        <svelte:boundary onerror={reportFailure}>
          <ActivePopup />
          {#snippet failed(error, reset)}
            {@render popupFailure(error, reset)}
          {/snippet}
        </svelte:boundary>
      {:catch error}
        {@render popupFailure(error, () => {
          popupAttempt += 1;
        })}
      {/await}
    {/key}
  {/if}
</div>

{#snippet popupFailure(error: unknown, reset: () => void)}
  <PopupShell
    title="This window stopped working"
    size="dialog"
    onclose={() => uiState.closePopup()}
  >
    {@render failure(error, reset)}
  </PopupShell>
{/snippet}

{#snippet failure(error: unknown, reset: () => void)}
  <Notice
    tone="error"
    title="Something went wrong"
    message={errorMessage(error, "This view could not be shown.")}
    action={{ label: "Try again", pendingLabel: "Retrying...", pending: false, run: reset }}
  />
{/snippet}

{#if !ready}
  <div class="startup-overlay">
    <AppLoader />
  </div>
{/if}

<style>
  .startup-overlay {
    position: fixed;
    inset: 0;
    z-index: var(--z-overlay);
  }

  .main-layout {
    display: flex;
    flex-direction: column;
    height: 100vh;
    height: 100dvh;
    overflow: hidden;
    position: relative;
  }

  .main-content {
    display: flex;
    flex: 1;
    min-height: 0;
    overflow: hidden;
  }

  .detail-wrapper {
    flex: 1;
    display: flex;
    flex-direction: column;
    min-width: 0;
    overflow: hidden;
  }

  @media (max-width: 768px), (max-height: 500px) and (pointer: coarse) {
    /* The sidebar fills the screen on mobile until a detail view opens. */
    .detail-wrapper {
      display: none;
    }

    .main-content.show-detail .detail-wrapper {
      display: flex;
      width: 100%;
      padding-bottom: var(--safe-area-bottom);
    }
  }
</style>
