<script lang="ts">
  import {
    ART_SOURCE_LABELS,
    PERFECT_MATCH_ONLY,
    THEME_SOURCE_LABELS,
  } from "../../../generated/settings";
  import type { AssetsForm } from "../../features/operations/assetsForm.svelte";
  import {
    artTypeSummary,
    collectionSummary,
    sourceSummary,
    workflowSummary,
  } from "../../features/operations/assetsPopup";
  import type { ScheduleController } from "../../features/operations/schedules.svelte";
  import { chosenTitles } from "../../utils/popupSelection";
  import { librarySummary } from "../../features/libraries.svelte";
  import Schedules from "../schedules/Schedules.svelte";

  let { controller, form }: { controller: ScheduleController<"assets">; form: AssetsForm } =
    $props();
</script>

<Schedules
  {controller}
  emptyMessage="No saved assets schedules."
  namePlaceholder="Nightly assets"
  unavailable={form.config.useSidebarItems
    ? "Sidebar items can only be run now. Select libraries to save a schedule."
    : undefined}
>
  {#snippet badges(schedule)}
    <span class="badge" data-tone="muted">{workflowSummary(schedule.config)}</span>
  {/snippet}
  {#snippet details(schedule)}
    {#if schedule.config.library_ids.length > 0}
      <div>
        Libraries: {librarySummary(schedule.config.library_ids, form.offeredLibraries)}
      </div>
    {/if}
    {#if schedule.config.all_collections || schedule.config.collection_groups?.length || schedule.config.collection_ids?.length}
      <div>
        Collections: {collectionSummary(
          !!schedule.config.all_collections,
          schedule.config.collection_groups,
          chosenTitles(schedule.config.collection_ids, form.collections()),
        )}
      </div>
    {/if}
    <div>Include unmonitored: {schedule.config.include_unmonitored ? "Yes" : "No"}</div>
    <div>
      Skip checked: {schedule.config.skip_recent_val}
      {schedule.config.skip_recent_unit}
    </div>
    {#if schedule.config.art}
      <div>Art types: {artTypeSummary(schedule.config.art.art_types)}</div>
      <div>
        Art sources:
        {sourceSummary(schedule.config.art.source_order, ART_SOURCE_LABELS)}
      </div>
      <div>
        Threshold: {schedule.config.art.threshold === PERFECT_MATCH_ONLY
          ? "Perfect match"
          : schedule.config.art.threshold}
      </div>
    {/if}
    {#if schedule.config.themes}
      <div>
        Theme sources:
        {sourceSummary(schedule.config.themes.source_order, THEME_SOURCE_LABELS)}
      </div>
    {/if}
  {/snippet}
</Schedules>
