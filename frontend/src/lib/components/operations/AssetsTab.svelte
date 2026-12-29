<script lang="ts">
  import { createMutation } from "@tanstack/svelte-query";
  import { onMount, type Snippet } from "svelte";
  import CardColumn from "../ui/CardColumn.svelte";
  import AssetsConfigurationPanel from "./AssetsConfigurationPanel.svelte";
  import AssetsResultsView from "./AssetsResultsView.svelte";
  import DownloadQueue from "./DownloadQueue.svelte";
  import AssetsSchedulePanel from "./AssetsSchedulePanel.svelte";
  import JobFooter from "./JobFooter.svelte";
  import { startAssetsMutation } from "../../../generated/rest/@tanstack/svelte-query.gen";
  import { assetsArtState, assetsThemesState } from "../../stores/assetsJobState.svelte";
  import { DEFAULT_CRON_EXPRESSION } from "../../utils/operations/cronPresets";
  import { OperationRun } from "../../features/operations/operationRun.svelte";
  import { AssetsForm } from "../../features/operations/assetsForm.svelte";
  import { ScheduleController } from "../../features/operations/schedules.svelte";

  let {
    isActive = false,
    onfooterchange,
  }: {
    isActive?: boolean;
    onfooterchange?: (footer: Snippet) => void;
  } = $props();

  const form = new AssetsForm(() => isActive);
  const run = new OperationRun("assets", {
    blocker: () => form.blocker,
    async start() {
      const result = await startJobRequest.mutateAsync({ body: form.request() });
      const messages: string[] = [];
      // An accepted run switches to results through its job state; a refused
      // one leaves the form exactly as it was.
      if (result.art !== "not_requested") assetsArtState.markStartAccepted();
      if (result.themes !== "not_requested") assetsThemesState.markStartAccepted();
      if (result.art === "already_running") messages.push("Art is already running.");
      if (result.themes === "already_running") messages.push("Themes are already running.");
      if (messages.length > 0) feedback.info(messages.join(" "));
    },
  });
  const { feedback } = run;
  const startJobRequest = createMutation(() => startAssetsMutation());
  const schedules = new ScheduleController({
    kind: "assets",
    isActive: () => isActive,
    cronExpression: DEFAULT_CRON_EXPRESSION,
    blocker: () =>
      form.config.useSidebarItems
        ? "A schedule runs over libraries or collections, not the sidebar's items"
        : form.blocker,
    settings: () => ({ kind: "assets", config: form.request() }),
    load: (schedule) => form.load(schedule.config),
  });

  $effect(() => form.save());

  onMount(() => {
    onfooterchange?.(assetsFooter);
  });
</script>

{#if !run.hasResults}
  <CardColumn>
    <!-- Downloads running outside an Assets run, such as choices made in an item. -->
    <DownloadQueue lane="art" label="Art downloads" />
    <DownloadQueue lane="theme" label="Theme downloads" />
    <AssetsConfigurationPanel {form} />

    <AssetsSchedulePanel controller={schedules} {form} />
  </CardColumn>
{:else}
  <AssetsResultsView />
{/if}

{#snippet assetsFooter()}
  <JobFooter {run} {schedules} />
{/snippet}
