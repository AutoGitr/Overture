<script module lang="ts">
  import Image from "@lucide/svelte/icons/image";
  import MountainSnow from "@lucide/svelte/icons/mountain-snow";
  import type { ArtType, AssetStatus } from "../../../generated/rest/types.gen";
  import type { MediaItemLike } from "../../rest/artDisplay";
  import type { ArtSubTab } from "../../router/routes";
  import { MEDIA_ICONS } from "../../utils/mediaIcons";

  type ArtTab<K extends ArtSubTab = ArtSubTab> = {
    key: K;
    label: string;
    icon: typeof Image;
    artType: ArtType;
    /** Null where the item has no such art, as a movie has no seasons. */
    status: (item: MediaItemLike) => AssetStatus | null;
  };

  /** What a movie or a collection has. */
  export const ART_TABS: readonly ArtTab<Exclude<ArtSubTab, "seasons">>[] = [
    {
      key: "poster",
      label: "Poster",
      icon: Image,
      artType: "poster",
      status: (item) => item.assets.poster.status,
    },
    {
      key: "background",
      label: "Background",
      icon: MountainSnow,
      artType: "background",
      status: (item) => item.assets.background.status,
    },
  ];

  export const SHOW_ART_TABS: readonly ArtTab[] = [
    ...ART_TABS,
    {
      key: "seasons",
      label: "Seasons",
      icon: MEDIA_ICONS.season,
      artType: "season_poster",
      status: (item) => item.season_posters_status,
    },
  ];
</script>

<script lang="ts" generics="K extends ArtSubTab">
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
    active: ArtSubTab | null;
    statuses: Partial<Record<ArtSubTab, StatusTone | null>>;
    /** Why a tab's status is what it is, shown on hover. */
    notes: Partial<Record<ArtSubTab, string | null>>;
    clearable: Partial<Record<ArtSubTab, boolean>>;
    clearDisabled?: boolean;
    clearSeason?: boolean;
    onselect: (tab: K) => void;
    onclear?: (tab: K) => void;
  } = $props();
</script>

{#each tabs as tab, index (tab.key)}
  <StatusTab
    icon={tab.icon}
    label={tab.label}
    active={active === tab.key}
    focusable={active === null ? index === 0 : active === tab.key}
    status={statuses[tab.key]}
    note={notes[tab.key]}
    onselect={() => onselect(tab.key)}
    clearLabel={tab.key === "seasons" && clearSeason
      ? "Clear season poster"
      : `Clear ${tab.label.toLowerCase()}`}
    onclear={clearable[tab.key] === true && onclear ? () => onclear(tab.key) : null}
    {clearDisabled}
  />
{/each}
