<script lang="ts">
  import type { InPlace } from "../../utils/draft.svelte";
  import type { SettingsDraft } from "../../stores/settingsState.svelte";
  import CheckRow from "../ui/CheckRow.svelte";

  let {
    draft: edited,
    enabled = $bindable(),
    disabled = false,
  }: {
    draft: InPlace<SettingsDraft>;
    /** Whether OvertureDB syncs its catalog; the app settings do not hold it. */
    enabled: boolean;
    /** The switch cannot change, such as while the catalog syncs. */
    disabled?: boolean;
  } = $props();
  let draft = $derived(edited.current);
</script>

<div class="options-col">
  <CheckRow
    label="Enable OvertureDB"
    hint="Downloads the OvertureDB catalog each day, so its art, themes and No theme flags are on offer."
    bind:checked={enabled}
    {disabled}
  />
  <CheckRow
    label="Trust OvertureDB's No theme flag"
    hint="A title OvertureDB marks as having no theme music counts as complete, and theme runs skip it."
    bind:checked={draft.overturedb_no_theme}
    disabled={!enabled}
  />
  <CheckRow
    label="Browse OvertureDB in the sidebar"
    hint="Lists the whole catalog beside your library, with filters for what each entry lacks, so gaps and mismatches are easy to spot. Edit an entry to save a draft, then contribute it to OvertureDB."
    bind:checked={draft.overturedb_browse}
    disabled={!enabled}
  />
</div>
