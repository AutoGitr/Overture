<script lang="ts">
  import { CURRENT_SELECTION, THEME_SOURCE_LABELS } from "../../../generated/settings";
  import { settingsState } from "../../stores/settingsState.svelte";
  import { sidebarState } from "../../stores/sidebarState.svelte";
  import type { AssetsForm } from "../../features/operations/assetsForm.svelte";
  import { SOURCE_ORDER_NOTE } from "../../features/operations/assetsPopup";
  import ArtWorkflowCard from "./ArtWorkflowCard.svelte";
  import CollectionChecklist from "./CollectionChecklist.svelte";
  import LibraryOptions from "../ui/LibraryOptions.svelte";
  import Select from "../ui/Select.svelte";
  import { errorMessage } from "../../utils/errors";
  import { toOptions } from "../../utils/selectOptions";
  import SidebarItemsOption from "./SidebarItemsOption.svelte";
  import SourceOrderList from "./SourceOrderList.svelte";
  import WorkflowCard from "./WorkflowCard.svelte";
  import WorkflowSection from "./WorkflowSection.svelte";

  let { form }: { form: AssetsForm } = $props();

  let config = $derived(form.config);
  const SKIP_UNITS = toOptions(["hours", "days"] as const);
</script>

<div class="option-card">
  <div class={["targets", { muted: config.useSidebarItems }]}>
    <LibraryOptions
      libraries={form.offeredLibraries}
      selected={config.useSidebarItems ? [] : form.selectedLibraries}
      onchange={(ids) => form.chooseLibraries(ids)}
      query={form.libraries}
      emptyMessage="No synced libraries found. Run Sync first."
    />
    {#if settingsState.hasServers}
      <CollectionChecklist
        groups={form.collectionGroups()}
        collections={form.collections()}
        choice={config.useSidebarItems ? undefined : form.collectionChoice}
        onchange={(choice) => form.chooseCollections(choice)}
      />
    {/if}
  </div>
  <SidebarItemsOption
    checked={config.useSidebarItems}
    sidebarItems={sidebarState.current}
    collectionIds={sidebarState.collections?.collectionIds}
    muted={!config.useSidebarItems && (form.selectedLibraries.length > 0 || form.collectionsChosen)}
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
      sourceOrder={form.themeSources.order}
      selectedSources={form.themeSources.chosen}
      required={[CURRENT_SELECTION]}
      labels={THEME_SOURCE_LABELS}
      unavailable={form.unavailableSources}
      ontoggle={form.themeSources.toggle}
      onmove={form.themeSources.move}
    />
  </WorkflowSection>
</WorkflowCard>

{#if form.catalogStatus.error}
  <div class="option-error">
    {errorMessage(form.catalogStatus.error, "Failed to load OvertureDB status")}
  </div>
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
