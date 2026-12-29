<script lang="ts">
  import Bell from "@lucide/svelte/icons/bell";
  import ChartColumn from "@lucide/svelte/icons/chart-column";
  import DatabaseBackup from "@lucide/svelte/icons/database-backup";
  import KeyRound from "@lucide/svelte/icons/key-round";
  import LoaderCircle from "@lucide/svelte/icons/loader-circle";
  import LogOut from "@lucide/svelte/icons/log-out";
  import Menu from "@lucide/svelte/icons/menu";
  import Settings from "@lucide/svelte/icons/settings";
  import {
    getBackupScheduleOptions,
    getStatsOptions,
    listApiKeysOptions,
    listBackupsOptions,
  } from "../../../generated/rest/@tanstack/svelte-query.gen";
  import { queryClient } from "../../rest/queryClient";
  import { session } from "../../auth/session.svelte";
  import { OPERATIONS } from "../../stores/operations";
  import { CatalogBrowsing } from "../../features/catalog/catalogBrowsing.svelte";
  import { uiState, type OperationsTab } from "../../stores/uiState.svelte";

  let { onLogout }: { onLogout: () => void } = $props();
  /** OvertureDB's popup is offered only while it is enabled in Settings. */
  const catalog = new CatalogBrowsing();
  const menuId = $props.id();
  let menu: HTMLElement;

  function openPopup(name: Parameters<typeof uiState.openPopupByName>[0]) {
    // The menu gives focus back to its button, where the popup returns it.
    menu.hidePopover();
    uiState.openPopupByName(name);
  }

  function openOperations(tab: OperationsTab) {
    menu.hidePopover();
    uiState.openOperations(tab);
  }

  // A popup whose data is fetched once the pointer or focus reaches its menu
  // item opens with that data in place, instead of growing as it arrives; the
  // popup shows a failure itself, so the prefetch drops it.
  function prefetchBackup() {
    queryClient.query(getBackupScheduleOptions()).catch(() => {});
    queryClient.query(listBackupsOptions()).catch(() => {});
  }

  function prefetchStats() {
    queryClient.query(getStatsOptions()).catch(() => {});
  }

  function prefetchApiKeys() {
    queryClient.query(listApiKeysOptions()).catch(() => {});
  }
</script>

<button
  type="button"
  class="btn btn-ghost btn-icon"
  title="Menu"
  aria-label="Open menu"
  popovertarget={menuId}
>
  <Menu size={18} />
</button>

<div id={menuId} class="menu menu-surface" popover="auto" bind:this={menu}>
  {#each ["renamer", "audit"] as const as tab (tab)}
    {const operation = $derived(OPERATIONS[tab])}
    <button
      type="button"
      class={["menu-option", { running: operation.running }]}
      onclick={() => openOperations(tab)}
      title={operation.label}
    >
      {#if operation.running}
        <LoaderCircle size={16} class="animate-spin" />
      {:else}
        <operation.icon size={16} />
      {/if}
      <span class="menu-label">{operation.label}</span>
    </button>
  {/each}
  <button
    type="button"
    class="menu-option"
    onpointerenter={prefetchBackup}
    onfocus={prefetchBackup}
    onclick={() => openPopup("backup")}
  >
    <DatabaseBackup size={16} />
    <span class="menu-label">Backup</span>
  </button>
  {#if catalog.enabled}
    <button type="button" class="menu-option" onclick={() => openPopup("overturedb")}>
      <img src="/brand/overturedb-tab.svg" width="16" height="16" alt="" />
      <span class="menu-label">OvertureDB</span>
    </button>
  {/if}
  <button
    type="button"
    class="menu-option"
    onpointerenter={prefetchStats}
    onfocus={prefetchStats}
    onclick={() => openPopup("stats")}
  >
    <ChartColumn size={16} />
    <span class="menu-label">Statistics</span>
  </button>
  <button
    type="button"
    class="menu-option"
    onpointerenter={prefetchApiKeys}
    onfocus={prefetchApiKeys}
    onclick={() => openPopup("api-keys")}
  >
    <KeyRound size={16} />
    <span class="menu-label">API keys</span>
  </button>
  <button type="button" class="menu-option" onclick={() => openPopup("notifications")}>
    <Bell size={16} />
    <span class="menu-label">Notifications</span>
  </button>
  <button type="button" class="menu-option" onclick={() => openPopup("settings")}>
    <Settings size={16} />
    <span class="menu-label">Settings</span>
  </button>
  {#if session.config.auth_mode !== "none"}
    <div class="menu-divider"></div>
    <button type="button" class="menu-option danger" onclick={onLogout}>
      <LogOut size={16} />
      <span class="menu-label">Logout</span>
    </button>
  {/if}
</div>

<style>
  .menu {
    position-area: block-end span-inline-start;
    inset: auto;
    min-width: 180px;
    max-height: calc(100% - var(--space-2));
    margin: var(--space-2) 0 0;
    overflow-y: auto;
  }

  /* Running operations are highlighted; a gap keeps two of them apart. */
  .menu:popover-open {
    display: flex;
    flex-direction: column;
    gap: 2px;
  }

  .menu-option {
    flex: none;
    gap: var(--space-3);
  }

  .menu-option.running {
    color: var(--accent);
    background: var(--accent-muted);
  }

  @media (hover: hover) {
    .menu-option.danger:hover {
      color: var(--danger);
      background: var(--danger-muted);
    }
  }

  .menu-divider {
    height: 1px;
    background: var(--surface-glass-border);
    margin: var(--space-1) var(--space-2);
  }

  @media (hover: none) and (pointer: coarse) {
    .btn {
      width: 44px;
      height: 44px;
      padding: 0;
    }
  }
</style>
