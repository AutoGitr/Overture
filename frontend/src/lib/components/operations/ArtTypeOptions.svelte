<script lang="ts">
  import type { ArtType, ServerAsset } from "../../../generated/rest/types.gen";
  import { ASSET_LABELS, ITEM_ART_TYPES, SEASON_ART_TYPES } from "../../../generated/settings";
  import { SEASON_ONLY } from "../../utils/artTypes";
  import CheckboxList from "../ui/CheckboxList.svelte";

  let {
    selected,
    enabled,
    hasShows,
    offersSeasons = true,
    ontoggle,
  }: {
    /** The chosen types the run has files for. */
    selected: readonly ServerAsset[];
    /** Whether anything the types apply to is chosen. */
    enabled: boolean;
    /** Whether shows are among what is chosen, which alone have season art. */
    hasShows: boolean;
    /** Whether season art is listed at all. */
    offersSeasons?: boolean;
    ontoggle: (type: ArtType) => void;
  } = $props();

  let options = $derived([
    ...ITEM_ART_TYPES.map((value) => ({
      value,
      label: ASSET_LABELS[value],
      disabled: !enabled,
    })),
    ...(offersSeasons ? SEASON_ART_TYPES : []).map((value) => ({
      value,
      label: ASSET_LABELS[value],
      disabled: !enabled || !hasShows,
      title: enabled && hasShows ? undefined : SEASON_ONLY,
    })),
  ]);
</script>

<CheckboxList {options} selected={enabled ? selected : []} {ontoggle} />
