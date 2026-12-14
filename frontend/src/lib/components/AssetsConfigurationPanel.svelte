<script lang="ts">
  import { THEME_SOURCE_LABELS } from "../../generated/settings";
  import { settingsState } from "../stores/settingsState.svelte";
  import { sidebarState } from "../stores/sidebarState.svelte";
  import type { AssetsForm } from "../utils/assetsForm.svelte";
  import { SOURCE_ORDER_NOTE } from "../utils/assetsPopup";
  import ArtWorkflowCard from "./ArtWorkflowCard.svelte";
  import CollectionChecklist from "./CollectionChecklist.svelte";
  import LibraryChecklist from "./LibraryChecklist.svelte";
  import Select from "./Select.svelte";
  import { toOptions } from "../utils/selectOptions";
  import SidebarItemsOption from "./SidebarItemsOption.svelte";
  import SourceOrderList from "./SourceOrderList.svelte";
  import WorkflowCard from "./WorkflowCard.svelte";
  import WorkflowSection from "./WorkflowSection.svelte";

  let {
    form,
    librariesLoading,
    librariesError,
    onretrylibraries,
    catalogStatusError,
  }: {
    form: AssetsForm;
    librariesLoading: boolean;
    librariesError: string;
    onretrylibraries: () => void;
    catalogStatusError: string;
  } = $props();

  let config = $derived(form.config);
  const SKIP_UNITS = toOptions(["hours", "days"] as const);
</script>

<div class="option-card">
  <div class={["targets", { muted: config.useSidebarItems }]}>
    <LibraryChecklist
      libraries={form.libraries}
      selectedIds={config.useSidebarItems ? [] : config.selectedLibraries}
      loading={librariesLoading}
      error={librariesError}
      onretry={onretrylibraries}
      emptyMessage="No synced libraries found. Run Sync first."
      ontoggle={(id) => form.toggleLibrary(id)}
      ontoggleall={(checked) => form.toggleAll(checked)}
    />
    {#if settingsState.current.collections_supported}
      <CollectionChecklist
        groups={form.collectionGroupOptions}
        choice={config.useSidebarItems
          ? undefined
          : { all: config.allCollections, groups: form.selectedCollectionGroups }}
        onchange={(choice) => form.chooseCollections(choice)}
        collections={form.collectionOptions}
        collectionIds={config.useSidebarItems ? [] : form.selectedCollectionIds}
        oncollectionschange={(ids) => form.chooseCollectionIds(ids)}
      />
    {/if}
  </div>
  <SidebarItemsOption
    checked={config.useSidebarItems}
    sidebarItems={sidebarState.current}
    collectionIds={sidebarState.collections?.collectionIds}
    muted={!config.useSidebarItems &&
      (config.selectedLibraries.length > 0 || form.collectionsChosen)}
    onchange={(selected) => (config.useSidebarItems = selected)}
  />
</div>

<div class="option-card">
  <span class="form-label">Options</span>
  <div class="filter-options">
    <label class="checkbox-group">
      <input type="checkbox" bind:checked={config.includeUnmonitored} />
      <span>Include unmonitored items</span>
    </label>
  </div>
  <div class="form-row skip-row" title="0 checks every item">
    <span>Skip items checked within</span>
    <!-- The amount and its unit wrap together. -->
    <span class="amount">
      <input
        type="number"
        class="number-input"
        aria-label="Skip items checked within"
        min="0"
        step="1"
        value={config.skipRecentVal}
        oninput={(event) =>
          // The server takes whole, non-negative amounts; an empty field is 0.
          (config.skipRecentVal = Math.max(0, Math.trunc(event.currentTarget.valueAsNumber || 0)))}
      />
      <Select label="Skip window unit" options={SKIP_UNITS} bind:value={config.skipRecentUnit} />
    </span>
  </div>
</div>

<ArtWorkflowCard {form} />

<WorkflowCard title="Themes" kind="theme" bind:enabled={config.enableThemes}>
  {#if form.collectionScope}
    <p class="hint">Collection themes use OvertureDB and ThemerrDB, never a YouTube search.</p>
  {/if}
  <WorkflowSection label="Sources" note={SOURCE_ORDER_NOTE}>
    <SourceOrderList
      sourceOrder={config.themeSourceOrder}
      selectedSources={config.selectedThemeSources}
      required={form.requiredSources}
      labels={THEME_SOURCE_LABELS}
      disabledSources={form.disabledSources}
      storageKey="theme"
      ontoggle={(source) => form.toggleThemeSource(source)}
      onmove={(source, target) => form.moveThemeSource(source, target)}
    />
  </WorkflowSection>
</WorkflowCard>

{#if catalogStatusError}
  <div class="option-error">{catalogStatusError}</div>
{/if}

<style>
  .amount {
    display: flex;
    gap: var(--space-2);
  }

  .targets {
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
  }

  .muted {
    opacity: 0.5;
  }

  .skip-row {
    flex-wrap: wrap;
  }
</style>
