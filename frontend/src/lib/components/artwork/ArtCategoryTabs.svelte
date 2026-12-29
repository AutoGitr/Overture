<script module lang="ts">
  import Image from "@lucide/svelte/icons/image";
  import MountainSnow from "@lucide/svelte/icons/mountain-snow";
  import type { ArtType, AssetStatus, MediaItemSummary } from "../../../generated/rest/types.gen";
  import { MEDIA_ICONS } from "../../utils/mediaIcons";

  type ArtTab<K extends ArtType = ArtType> = {
    artType: K;
    label: string;
    icon: typeof Image;
    /** Null where the item has no such art, as a movie has no seasons. */
    status: (item: MediaItemSummary) => AssetStatus | null;
  };

  /** What a movie or a collection has. */
  export const ART_TABS: readonly ArtTab<Exclude<ArtType, "season_poster">>[] = [
    {
      label: "Poster",
      icon: Image,
      artType: "poster",
      status: (item) => item.assets.poster.status,
    },
    {
      label: "Background",
      icon: MountainSnow,
      artType: "background",
      status: (item) => item.assets.background.status,
    },
  ];

  export const SHOW_ART_TABS: readonly ArtTab[] = [
    ...ART_TABS,
    {
      label: "Seasons",
      icon: MEDIA_ICONS.season,
      artType: "season_poster",
      status: (item) => item.season_posters_status,
    },
  ];
</script>

<script lang="ts" generics="K extends ArtType">
  import type { StatusTone } from "../../utils/sidebar/sidebarShared";
  import StatusTab from "../ui/StatusTab.svelte";

  let {
    tabs,
    active,
    statuses,
    notes,
    clearable,
    clearDisabled = false,
    clearSeason = false,
    onselect,
    onclear,
  }: {
    tabs: readonly ArtTab<K>[];
    /** Null outside the art mode, where the tabs only open it. */
    active: ArtType | null;
    statuses: Partial<Record<ArtType, StatusTone | null>>;
    /** Why a tab's status is what it is, shown on hover. */
    notes: Partial<Record<ArtType, string | null>>;
    clearable: Partial<Record<ArtType, boolean>>;
    clearDisabled?: boolean;
    clearSeason?: boolean;
    onselect: (tab: K) => void;
    onclear?: (tab: K) => void;
  } = $props();
</script>

{#each tabs as tab, index (tab.artType)}
  <StatusTab
    icon={tab.icon}
    label={tab.label}
    active={active === tab.artType}
    focusable={active === null ? index === 0 : active === tab.artType}
    status={statuses[tab.artType]}
    note={notes[tab.artType]}
    onselect={() => onselect(tab.artType)}
    clearLabel={tab.artType === "season_poster" && clearSeason
      ? "Clear season poster"
      : `Clear ${tab.label.toLowerCase()}`}
    onclear={clearable[tab.artType] === true && onclear ? () => onclear(tab.artType) : null}
    {clearDisabled}
  />
{/each}
