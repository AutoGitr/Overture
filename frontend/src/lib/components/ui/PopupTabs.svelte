<script lang="ts" generics="T extends string">
  import type Image from "@lucide/svelte/icons/image";
  import LoaderCircle from "@lucide/svelte/icons/loader-circle";

  let {
    tabs,
    active,
    label,
    idPrefix,
    onselect,
  }: {
    tabs: readonly { id: T; label: string; icon: typeof Image; running?: boolean }[];
    active: T;
    /** Names the tab list for assistive technology. */
    label: string;
    /** Prefixes the ids of each tab and the panel it controls. */
    idPrefix: string;
    onselect: (tab: T) => void;
  } = $props();

  /** The tab *key* moves to from the one at *index*, wrapping at the ends. */
  function target(key: string, index: number): (typeof tabs)[number] | undefined {
    switch (key) {
      case "ArrowRight": {
        return tabs[(index + 1) % tabs.length];
      }
      case "ArrowLeft": {
        return tabs.at(Math.max(index, 0) - 1);
      }
      case "Home": {
        return tabs[0];
      }
      case "End": {
        return tabs.at(-1);
      }
    }
    return undefined;
  }

  /** The arrow keys, Home and End move between tabs, which are one Tab stop. */
  function onkeydown(event: KeyboardEvent & { currentTarget: HTMLElement }) {
    const tab = target(
      event.key,
      tabs.findIndex((each) => each.id === active),
    );
    if (!tab) return;
    event.preventDefault();
    onselect(tab.id);
    const id = CSS.escape(`${idPrefix}-tab-${tab.id}`);
    event.currentTarget.querySelector<HTMLElement>(`#${id}`)?.focus();
  }
</script>

<!-- Rendered in a popup's header under its title, so the tabs never scroll
     away with the body. -->
<div class="popup-tabs" role="tablist" aria-label={label} tabindex="-1" {onkeydown}>
  {#each tabs as tab (tab.id)}
    <button
      type="button"
      id="{idPrefix}-tab-{tab.id}"
      class={["popup-tab", { active: active === tab.id }]}
      onclick={() => onselect(tab.id)}
      role="tab"
      aria-selected={active === tab.id}
      tabindex={active === tab.id ? 0 : -1}
      aria-controls="{idPrefix}-panel-{tab.id}"
    >
      <tab.icon size={15} />
      <span class="tab-label">{tab.label}</span>
      {#if tab.running}
        <span class="tab-badge" title="Running">
          <LoaderCircle size={13} class="animate-spin" />
        </span>
      {/if}
    </button>
  {/each}
</div>

<style>
  .popup-tabs {
    flex: 1 1 auto;
    min-width: 0;
    display: flex;
    gap: var(--space-1);
    padding: var(--space-1);
    background: var(--bg-secondary);
    border: var(--border-subtle);
    border-radius: var(--radius-md);
    container-type: inline-size;
  }

  .popup-tab {
    flex: 1 1 0;
    min-width: 0;
    display: flex;
    align-items: center;
    justify-content: center;
    gap: var(--space-2);
    padding: 6px var(--space-3);
    border: none;
    border-radius: var(--radius-sm);
    background: transparent;
    color: var(--text-secondary);
    font-size: var(--text-sm);
    font-weight: 500;
    white-space: nowrap;
    cursor: pointer;
  }

  @media (hover: hover) {
    .popup-tab:hover {
      color: var(--text-primary);
      background: var(--bg-hover);
    }
  }

  .popup-tab.active {
    color: var(--accent-text);
    background: var(--accent-fill);
    font-weight: 600;
  }

  .tab-label {
    overflow: hidden;
    text-overflow: ellipsis;
  }

  /* Too narrow for every label: the other tabs keep only their icons, and
     their names for assistive technology. */
  @container (max-width: 34rem) {
    .popup-tab:not(.active) .tab-label {
      position: absolute;
      width: 1px;
      height: 1px;
      overflow: hidden;
      clip-path: inset(50%);
      white-space: nowrap;
    }

    .popup-tab.active {
      flex-grow: 3;
    }
  }

  .tab-badge {
    display: inline-flex;
    align-items: center;
    justify-content: center;
  }
</style>
