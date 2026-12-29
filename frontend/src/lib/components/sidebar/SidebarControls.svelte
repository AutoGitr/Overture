<script lang="ts">
  import ArrowDownWideNarrow from "@lucide/svelte/icons/arrow-down-wide-narrow";
  import ArrowUpDown from "@lucide/svelte/icons/arrow-up-down";
  import ArrowUpNarrowWide from "@lucide/svelte/icons/arrow-up-narrow-wide";
  import ChevronDown from "@lucide/svelte/icons/chevron-down";
  import Funnel from "@lucide/svelte/icons/funnel";
  import Search from "@lucide/svelte/icons/search";
  import X from "@lucide/svelte/icons/x";
  import type { SelectOption } from "../../utils/selectOptions";
  import type { SidebarSearchField } from "../../utils/sidebar/sidebarSearches";
  import type { SidebarSortDir } from "../../utils/sidebar/sidebarShared";
  import {
    defaultSortDir,
    shortSortLabel,
    type SidebarSortField,
  } from "../../utils/sidebar/sidebarSorts";
  import Select from "../ui/Select.svelte";

  let {
    searchFields,
    placeholder,
    sortFields,
    filtersOpen,
    activeFilters,
    searchQuery,
    searchField,
    sortField,
    sortDir,
    onOpenFilters,
    onResetFilters,
    onSearchQueryChange,
    onSearchFieldChange,
    onSetSort,
  }: {
    searchFields: SelectOption<SidebarSearchField>[];
    placeholder: string;
    /** Sort fields to choose from, the default first. */
    sortFields: SelectOption<SidebarSortField>[];
    filtersOpen: boolean;
    /** How many filters narrow the list; Reset filters clears them. */
    activeFilters: number;
    searchQuery: string;
    searchField: SidebarSearchField;
    sortField: SidebarSortField;
    sortDir: SidebarSortDir;
    onOpenFilters: () => void;
    onResetFilters: () => void;
    onSearchQueryChange: (value: string) => void;
    onSearchFieldChange: (field: SidebarSearchField) => void;
    onSetSort: (field: SidebarSortField, dir: SidebarSortDir) => void;
  } = $props();

  let searchInput: HTMLInputElement;

  let isDefaultSort = $derived(sortField === sortFields[0]?.value && sortDir === "asc");
  let sortOptions = $derived(
    sortFields.map((entry) =>
      entry.value === sortField
        ? { ...entry, detail: sortDir === "asc" ? "Ascending" : "Descending" }
        : entry,
    ),
  );

  function focusSearch() {
    searchInput.focus({ preventScroll: true });
  }

  /** `/` outside a text field, or Ctrl/Cmd+K anywhere, jumps to the search box. */
  function focusSearchShortcut(event: KeyboardEvent) {
    if (event.defaultPrevented || event.altKey) return;
    const { target } = event;
    const shortcut =
      event.ctrlKey || event.metaKey
        ? event.key.toLowerCase() === "k"
        : event.key === "/" &&
          !(
            target instanceof HTMLElement &&
            (target.isContentEditable || target.matches("input, textarea"))
          );
    if (!shortcut) return;
    focusSearch();
    // An open modal makes the sidebar inert; leave the key to the browser then.
    if (document.activeElement !== searchInput) return;
    event.preventDefault();
    searchInput.select();
  }
</script>

<svelte:window onkeydown={focusSearchShortcut} />

<div class="sidebar-controls">
  <div class={["filters", { active: activeFilters > 0 }]}>
    <button
      type="button"
      class="btn btn-ghost btn-icon filter-btn"
      onclick={onOpenFilters}
      aria-label="Open filters"
      aria-haspopup="dialog"
      aria-expanded={filtersOpen}
      title={activeFilters ? `Filters (${activeFilters} active)` : "Filters"}
    >
      <!-- A filled funnel marks active filters, with how many. -->
      <Funnel size={16} fill={activeFilters ? "currentColor" : "none"} />
      {#if activeFilters}<span class="filter-count" aria-hidden="true">{activeFilters}</span>{/if}
    </button>
    {#if activeFilters}
      <button
        type="button"
        class="btn btn-ghost btn-icon reset-btn"
        onclick={onResetFilters}
        aria-label="Reset filters"
        title="Reset filters"><X size={12} /></button
      >
    {/if}
  </div>

  <div class="search-wrapper">
    <Select
      label="Choose search field"
      title="Search by field"
      options={searchFields}
      accented={searchField !== "title"}
      bind:value={
        () => searchField,
        (field) => {
          onSearchFieldChange(field);
          focusSearch();
        }
      }
      onrechoose={focusSearch}
    >
      {#snippet trigger()}
        <Search size={13} />
        <ChevronDown size={11} />
      {/snippet}
    </Select>

    <input
      type="text"
      class="search-input"
      bind:this={searchInput}
      aria-label="Search sidebar"
      {placeholder}
      value={searchQuery}
      oninput={(event) => onSearchQueryChange(event.currentTarget.value)}
    />

    {#if searchQuery}
      <button
        type="button"
        class="search-clear-btn"
        aria-label="Clear search"
        title="Clear search"
        onclick={() => {
          onSearchQueryChange("");
          focusSearch();
        }}
      >
        <X size={12} />
      </button>
    {:else}
      <kbd class="search-kbd" aria-hidden="true">/</kbd>
    {/if}
  </div>

  <Select
    label="Choose sort order"
    title="Sort order"
    options={sortOptions}
    accented={!isDefaultSort}
    bind:value={() => sortField, (field) => onSetSort(field, defaultSortDir(field))}
    onrechoose={() => onSetSort(sortField, sortDir === "asc" ? "desc" : "asc")}
  >
    {#snippet trigger()}
      {#if isDefaultSort}
        <ArrowUpDown size={13} />
      {:else}
        {#if sortDir === "asc"}
          <ArrowUpNarrowWide size={13} />
        {:else}
          <ArrowDownWideNarrow size={13} />
        {/if}
        <span class="sort-field-label">{shortSortLabel(sortField)}</span>
      {/if}
    {/snippet}
  </Select>
</div>

<style>
  .sidebar-controls {
    display: flex;
    align-items: center;
    gap: var(--space-1);
    padding: var(--space-2);
    border-bottom: var(--border-subtle);
  }

  /* Active filters and their reset share one outlined control. A border,
     unlike an inset shadow, keeps the buttons' hover fill inside the outline. */
  .filters {
    display: flex;
    flex-shrink: 0;
    border: 1px solid transparent;
    border-radius: var(--radius-sm);
  }

  .filters.active {
    color: var(--accent);
    background: var(--accent-muted);
    border-color: var(--accent);
  }

  .filters .btn {
    color: inherit;
    border-radius: calc(var(--radius-sm) - 1px);
  }

  .filter-btn {
    gap: var(--space-1);
  }

  .reset-btn {
    padding-inline: var(--space-1);
  }

  .filter-count {
    font-size: var(--text-xs);
    font-variant-numeric: tabular-nums;
  }

  .sort-field-label {
    font-size: var(--text-xs);
    font-weight: 600;
    letter-spacing: 0.02em;
    color: var(--accent);
  }

  .search-wrapper {
    --select-border-width: 0 1px 0 0;
    --select-radius: var(--radius-sm) 0 0 var(--radius-sm);
    display: flex;
    flex: 1;
    align-items: center;
    gap: var(--space-1);
    min-width: 0;
    padding-inline-end: var(--space-2);
    color: var(--text-tertiary);
    background: var(--field-bg);
    border: var(--border-muted);
    border-radius: var(--radius-sm);
  }

  .search-wrapper:focus-within {
    border-color: var(--accent);
    box-shadow: var(--focus-ring);
  }

  .search-clear-btn {
    display: flex;
    align-items: center;
    justify-content: center;
    flex-shrink: 0;
    padding: 2px;
    color: var(--text-tertiary);
    cursor: pointer;
    background: transparent;
    border: none;
    border-radius: 50%;
  }

  @media (hover: hover) {
    .search-clear-btn:hover {
      color: var(--text-primary);
      background: var(--bg-hover);
    }
  }

  .search-wrapper:focus-within .search-kbd {
    display: none;
  }

  .search-kbd {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    padding: 1px 5px;
    font-family: var(--font-mono);
    font-size: var(--text-xs);
    color: var(--text-tertiary);
    background: var(--bg-secondary);
    border: var(--border-subtle);
    border-radius: var(--radius-sm);
    line-height: 1.2;
    pointer-events: none;
    -webkit-user-select: none;
    user-select: none;
  }

  .search-input {
    flex: 1;
    min-width: 0;
    padding: var(--space-2) 0;
    color: var(--text-primary);
    font-size: var(--text-sm);
    background: transparent;
    border: none;
    /* The wrapper draws the field; the input is only its text. */
    box-shadow: none;
  }
</style>
