<script lang="ts">
  import type { ArtType, ServerAsset } from "../../../generated/rest/types.gen";
  import ArtTypeOptions from "./ArtTypeOptions.svelte";

  let {
    artTypes,
    hasSelectedFolders,
    hasShowFolders,
    themeChecked,
    ontoggletype,
    ontoggletheme,
  }: {
    artTypes: readonly ServerAsset[];
    hasSelectedFolders: boolean;
    hasShowFolders: boolean;
    themeChecked: boolean;
    ontoggletype: (type: ArtType) => void;
    ontoggletheme: (checked: boolean) => void;
  } = $props();
</script>

<div class={["option-card", { "option-card-disabled": !hasSelectedFolders }]}>
  <span class="form-label">Check for</span>
  <ArtTypeOptions
    selected={artTypes}
    enabled={hasSelectedFolders}
    hasShows={hasShowFolders}
    ontoggle={ontoggletype}
  />
  <label class="checkbox-group">
    <input
      type="checkbox"
      checked={themeChecked}
      disabled={!hasSelectedFolders}
      onchange={(event) => ontoggletheme(event.currentTarget.checked)}
    />
    <span>Themes</span>
  </label>
</div>
