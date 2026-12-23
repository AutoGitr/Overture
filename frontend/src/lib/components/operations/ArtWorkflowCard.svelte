<script lang="ts">
  import {
    ART_SOURCE_LABELS,
    MATCH_THRESHOLD_MAX,
    PERFECT_MATCH_ONLY,
  } from "../../../generated/settings";
  import type { AssetsForm } from "../../features/operations/assetsForm.svelte";
  import { SOURCE_ORDER_NOTE } from "../../features/operations/assetsPopup";
  import { distanceBand } from "../../utils/artwork/matchStatus";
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
      selected={config.artTypes}
      enabled={form.hasSelectedLibraries}
      hasShows={form.hasShowLibraries}
      offersSeasons={!form.collectionScope || form.hasShowLibraries}
      ontoggle={(artType) => form.toggleArtType(artType)}
    />
  </WorkflowSection>

  <WorkflowSection label="Sources" note={SOURCE_ORDER_NOTE}>
    <SourceOrderList
      sourceOrder={config.artSourceOrder}
      selectedSources={config.selectedArtSources}
      required={form.requiredSources}
      labels={ART_SOURCE_LABELS}
      unavailable={form.unavailableSources}
      storageKey="art"
      ontoggle={(source) => form.toggleArtSource(source)}
      onmove={(source, target) => form.moveArtSource(source, target)}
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
        disabled={!form.localArtMatchingEnabled}
        class="flex-1"
      />
      {#if config.threshold === PERFECT_MATCH_ONLY}
        <span class="badge badge-success">Perfect match</span>
      {:else}
        {const band = $derived(distanceBand(config.threshold))}
        <span class={["badge", `badge-${band.tone}`]}>
          {config.threshold} - {band.label}
        </span>
      {/if}
    </div>
  </WorkflowSection>
</WorkflowCard>
