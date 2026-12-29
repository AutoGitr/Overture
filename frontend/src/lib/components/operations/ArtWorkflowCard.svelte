<script lang="ts">
  import {
    ART_SOURCE_LABELS,
    CURRENT_SELECTION,
    MATCH_THRESHOLD_MAX,
    PERFECT_MATCH_ONLY,
  } from "../../../generated/settings";
  import type { AssetsForm } from "../../features/operations/assetsForm.svelte";
  import { SOURCE_ORDER_NOTE } from "../../features/operations/assetsPopup";
  import { distanceBand } from "../../utils/artwork/matchDistance";
  import ArtTypeOptions from "./ArtTypeOptions.svelte";
  import SourceOrderList from "./SourceOrderList.svelte";
  import WorkflowCard from "./WorkflowCard.svelte";
  import WorkflowSection from "./WorkflowSection.svelte";

  let { form }: { form: AssetsForm } = $props();

  let config = $derived(form.config);
</script>

<WorkflowCard title="Art" kind="art" bind:enabled={config.enableArt}>
  <WorkflowSection label="Types">
    <!-- Collections have no seasons, so only a show library offers season art. -->
    <ArtTypeOptions
      selected={form.artTypesToRun}
      enabled={form.hasSelectedLibraries}
      hasShows={form.hasShowLibraries}
      offersSeasons={!form.collectionScope || form.hasShowLibraries}
      ontoggle={(artType) => form.toggleArtType(artType)}
    />
  </WorkflowSection>

  <WorkflowSection label="Sources" note={SOURCE_ORDER_NOTE}>
    <SourceOrderList
      sourceOrder={form.artSources.order}
      selectedSources={form.artSources.chosen}
      required={[CURRENT_SELECTION]}
      labels={ART_SOURCE_LABELS}
      unavailable={form.unavailableSources}
      ontoggle={form.artSources.toggle}
      onmove={form.artSources.move}
    />
  </WorkflowSection>

  <WorkflowSection label="Local art matching">
    <div class="form-row">
      <span class="form-label">Distance threshold:</span>
      <input
        type="range"
        min={PERFECT_MATCH_ONLY}
        max={MATCH_THRESHOLD_MAX}
        bind:value={config.threshold}
        disabled={!form.artSources.active.includes("local_art_matching")}
        class="flex-1"
      />
      {#if config.threshold === PERFECT_MATCH_ONLY}
        <span class="badge" data-tone="success">Perfect match</span>
      {:else}
        {const band = $derived(distanceBand(config.threshold))}
        <span class="badge" data-tone={band.tone}>
          {config.threshold} - {band.label}
        </span>
      {/if}
    </div>
  </WorkflowSection>
</WorkflowCard>
