<script lang="ts">
  import { onDestroy } from "svelte";
  import EyeOff from "@lucide/svelte/icons/eye-off";
  import Sparkles from "@lucide/svelte/icons/sparkles";
  import type { MediaIcon } from "../../utils/mediaIcons";
  import type { StatusTone } from "../../utils/sidebar/sidebarShared";
  import SidebarAssetBadges from "./SidebarAssetBadges.svelte";
  import FallbackImage from "../ui/FallbackImage.svelte";

  /** How long the pointer rests on a row before its page is fetched: sweeping across rows fetches none. */
  const HOVER_INTENT_MS = 80;

  let {
    style,
    index,
    active,
    title,
    label,
    meta = null,
    icon: Icon,
    src,
    posterHref = null,
    draft = false,
    smart = false,
    unmonitored = false,
    artStatus,
    themeStatus,
    onSelect,
    onOpenArt,
    onOpenThemes,
    onPrefetch,
  }: {
    style: string;
    index: number;
    active: boolean;
    title: string;
    /** What choosing the row does, for assistive technology. */
    label: string;
    meta?: string | number | null;
    icon: MediaIcon;
    src: string | null;
    /** Where the poster opens full size. */
    posterHref?: string | null;
    /** The entry has an unpublished draft. */
    draft?: boolean;
    /** The row is a smart collection. */
    smart?: boolean;
    unmonitored?: boolean;
    artStatus: StatusTone;
    /** Null where a row can have no theme. */
    themeStatus: StatusTone | null;
    onSelect: () => void | Promise<void>;
    onOpenArt: () => void | Promise<void>;
    onOpenThemes: () => void | Promise<void>;
    /** Fetch what the row's page shows, as the pointer or focus suggests it opens next. */
    onPrefetch?: () => void;
  } = $props();

  let hoverIntent: ReturnType<typeof setTimeout> | undefined;
  // A row filtered or scrolled away under the pointer has nothing left to fetch.
  onDestroy(() => clearTimeout(hoverIntent));
</script>

<div
  {style}
  class={["sidebar-item", { active, alt: index % 2 !== 0 }]}
  role="presentation"
  onpointerenter={() => (hoverIntent = setTimeout(() => onPrefetch?.(), HOVER_INTENT_MS))}
  onpointerleave={() => clearTimeout(hoverIntent)}
  onfocusin={onPrefetch}
>
  {#snippet placeholder()}
    <div class="item-poster-placeholder">
      <Icon size={16} />
    </div>
  {/snippet}

  <!-- The virtual list mounts only rows near the viewport, so a row's image
         is wanted now: lazy loading would only add another visibility check. -->
  {#snippet poster()}
    <FallbackImage {src} alt="" loading="eager" loadDelayMs={100} {placeholder} />
  {/snippet}

  {#if posterHref}
    <a
      href={posterHref}
      target="_blank"
      rel="noopener noreferrer"
      class="item-poster"
      aria-label="Open poster for {title} in new tab"
      title="Open poster in new tab"
    >
      {@render poster()}
    </a>
  {:else}
    <div class="item-poster">
      {@render poster()}
    </div>
  {/if}

  <button type="button" class="sidebar-item-main" aria-label={label} onclick={onSelect}>
    <div class="item-info">
      <span class="item-title truncate">{title}</span>
      <div class="item-meta">
        {#if meta}
          <span>{meta}</span>
        {/if}
        {#if draft}<span class="badge" data-tone="warning">Draft</span>{/if}
        {#if smart}
          <span class="smart" title="Smart collection"
            ><Sparkles size={12} aria-hidden="true" /><span class="sr-only">Smart collection</span
            ></span
          >
        {/if}
        {#if unmonitored}
          <EyeOff size={12} class="item-unmonitored" />
        {/if}
      </div>
    </div>
  </button>

  <SidebarAssetBadges {title} {artStatus} {themeStatus} onart={onOpenArt} onthemes={onOpenThemes} />
</div>

<style>
  .sidebar-item {
    position: relative;
    isolation: isolate;
    box-sizing: border-box;
    display: flex;
    align-items: center;
    gap: var(--space-3);
    padding: var(--space-2) var(--space-3);
    text-align: left;
    background: transparent;
    border: 1px solid transparent;
    cursor: pointer;
    transition: background-color 0.12s ease;
  }

  .sidebar-item::before {
    content: "";
    position: absolute;
    left: 3px;
    top: 50%;
    transform: translateY(-50%) scaleY(0);
    width: 3px;
    height: 36px;
    border-radius: var(--radius-full);
    background: var(--accent);
    opacity: 0;
    pointer-events: none;
    transition:
      transform 0.15s cubic-bezier(0.16, 1, 0.3, 1),
      opacity 0.15s ease;
  }

  .sidebar-item.active::before {
    transform: translateY(-50%) scaleY(1);
    opacity: 1;
  }

  .sidebar-item-main {
    display: flex;
    flex: 1;
    align-items: center;
    gap: var(--space-3);
    min-width: 0;
    height: 100%;
    text-align: left;
    background: transparent;
    border: 0;
    cursor: pointer;
  }

  .sidebar-item-main::after {
    content: "";
    position: absolute;
    inset: 0;
    z-index: 1;
  }

  .sidebar-item-main:focus-visible::after {
    outline: 2px solid var(--accent);
    outline-offset: -2px;
  }

  .sidebar-item.alt {
    background: var(--row-alt-bg);
  }

  @media (hover: hover) {
    .sidebar-item:hover {
      background: var(--bg-hover);
    }
  }

  .sidebar-item.active {
    background: var(--bg-tertiary);
  }

  .item-poster {
    flex-shrink: 0;
    width: 46px;
    height: 69px;
    overflow: hidden;
    background: var(--bg-tertiary);
    border-radius: 4px;
    display: block;
    text-decoration: none;
  }

  a.item-poster {
    position: relative;
    z-index: 2;
    cursor: pointer;
  }

  @media (hover: hover) {
    a.item-poster:hover {
      opacity: 0.8;
    }
  }

  a.item-poster:focus-visible {
    outline: 2px solid var(--accent);
    outline-offset: 2px;
  }

  .item-poster-placeholder {
    display: flex;
    align-items: center;
    justify-content: center;
    width: 100%;
    height: 100%;
    color: var(--text-tertiary);
  }

  .item-info {
    display: flex;
    flex: 1;
    flex-direction: column;
    gap: 2px;
    min-width: 0;
  }

  .item-title {
    color: var(--text-primary);
    font-size: var(--text-sm);
    font-weight: 500;
  }

  .item-meta {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    color: var(--text-tertiary);
    font-size: var(--text-xs);
  }

  .smart {
    display: inline-flex;
    color: var(--accent);
  }

  .sidebar-item :global(.item-unmonitored) {
    color: var(--text-tertiary);
  }
</style>
