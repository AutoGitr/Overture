<script lang="ts">
  import type { AssetsArtJobEvent, AssetsThemesJobEvent } from "../../../generated/ws";
  import DownloadQueue from "./DownloadQueue.svelte";
  import JobPanel from "./JobPanel.svelte";
  import {
    type AssetsJobState,
    assetsArtState,
    assetsThemesState,
  } from "../../stores/assetsJobState.svelte";
  import type { DownloadLane } from "../../stores/downloadState.svelte";
  import { settingsState } from "../../stores/settingsState.svelte";
  import { workflowStatusLabel } from "../../features/operations/assetsPopup";

  type Run = AssetsJobState<AssetsArtJobEvent | AssetsThemesJobEvent>;

  const WORKFLOWS: { lane: DownloadLane; title: string; unit: string; run: Run }[] = [
    { lane: "art", title: "Art", unit: "slots", run: assetsArtState },
    { lane: "theme", title: "Themes", unit: "items", run: assetsThemesState },
  ];

  function workers(lane: DownloadLane): number {
    const settings = settingsState.current;
    return lane === "art" ? settings.art_download_workers : settings.theme_download_workers;
  }

  /** Once a running run has queued a download, each lane worker keeps a row until it ends. */
  function reserved(run: Run, lane: DownloadLane): number {
    return run.running && run.count("Queued") > 0 ? workers(lane) : 0;
  }
</script>

<!-- Each run is a few rows of the Operations grid, so their logs share its room. -->
{#each WORKFLOWS as { lane, title, unit, run } (lane)}
  {#if run.hasRun}
    <JobPanel
      kind={lane}
      job={run}
      {unit}
      {title}
      status={workflowStatusLabel(run)}
      stats={[
        {
          label: "queued",
          value: run.unsettled,
          title: "Downloads waiting or still running",
          tone: "info",
        },
        {
          label: "downloaded",
          value: run.count("Downloaded"),
          title: "Files downloaded and saved to disk",
          tone: "success",
        },
        {
          label: "adopted",
          value: run.count("Adopted"),
          title: "Existing file kept and linked to an art URL or YouTube ID",
          tone: "violet",
        },
        { label: "skipped", value: run.count("Skipped") },
        { label: "no match", value: run.count("No match"), tone: "warning" },
        { label: "errors", value: run.count("Error"), tone: "danger" },
      ]}
    >
      {#snippet sections()}
        <DownloadQueue {lane} label="Downloads" reserved={reserved(run, lane)} />
      {/snippet}
    </JobPanel>
  {/if}
{/each}
