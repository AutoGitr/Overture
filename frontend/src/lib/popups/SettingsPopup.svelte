<script lang="ts">
  import { createMutation, createQuery, useQueryClient } from "@tanstack/svelte-query";
  import { invalidateTags } from "../rest/cache";
  import {
    getCatalogStatusOptions,
    getSettingsOptions,
    setCatalogEnabledMutation,
    updateSettingsMutation,
  } from "../../generated/rest/@tanstack/svelte-query.gen";
  import { ASPECT_TOLERANCES, DEFAULT_APP_SETTINGS } from "../../generated/settings";
  import { createNotifier } from "../stores/notificationState.svelte";
  import { SectionView, setSectionView } from "../stores/sectionState.svelte";
  import { catalogSyncState } from "../stores/jobStates.svelte";
  import { settingsState, type SettingsDraft } from "../stores/settingsState.svelte";
  import { uiState } from "../stores/uiState.svelte";
  import {
    applyAppearancePreferences,
    DEFAULT_APPEARANCE,
    loadAppearancePreferences,
    saveAppearancePreferences,
    type AppearancePreferences,
    type ThemeMode,
  } from "../utils/appearance";
  import { delayedFlag } from "../utils/delayedFlag.svelte";
  import { draftOf } from "../utils/draft.svelte";
  import { errorMessage } from "../utils/errors";
  import CardColumn from "../components/ui/CardColumn.svelte";
  import PopupShell from "../components/ui/PopupShell.svelte";
  import DataStatus from "../components/ui/DataStatus.svelte";
  import ColorInput from "../components/ui/ColorInput.svelte";
  import GlobalCollectionDefaults from "../components/settings/GlobalCollectionDefaults.svelte";
  import OvertureDbSettings from "../components/settings/OvertureDbSettings.svelte";
  import PopupSection from "../components/ui/PopupSection.svelte";
  import SegmentedControl from "../components/ui/SegmentedControl.svelte";
  import Select from "../components/ui/Select.svelte";
  import type { SelectOption } from "../utils/selectOptions";
  import CheckRow from "../components/ui/CheckRow.svelte";
  import FieldRow from "../components/ui/FieldRow.svelte";

  const THEMES: readonly (readonly [ThemeMode, string])[] = [
    ["system", "System"],
    ["light", "Light"],
    ["dark", "Dark"],
  ];

  const AUTO_ADVANCE: readonly (readonly [SettingsDraft["auto_advance"], string])[] = [
    ["off", "Off"],
    ["slots", "Slots"],
    ["slots_and_items", "Slots and items"],
  ];
  const WORKFLOWS: SelectOption<SettingsDraft["workflow"]>[] = [
    { value: "art", label: "Art" },
    { value: "art_and_themes", label: "Art & Themes" },
    { value: "themes", label: "Themes" },
  ];
  const AUTO_UNMONITOR: SelectOption<SettingsDraft["auto_unmonitor"]>[] = [
    { value: "off", label: "Off" },
    { value: "art", label: "Art complete" },
    { value: "theme", label: "Theme complete" },
    { value: "art_or_theme", label: "Art or theme complete" },
    { value: "art_and_theme", label: "Art and theme complete" },
  ];
  const ASPECT_TOLERANCE_OPTIONS: SelectOption<SettingsDraft["aspect_ratio_tolerance"]>[] = [
    { value: "strict", label: `Strict (+/-${percent(ASPECT_TOLERANCES.strict)})` },
    { value: "lenient", label: `Lenient (+/-${percent(ASPECT_TOLERANCES.lenient)})` },
    { value: "off", label: "Off (any ratio)" },
  ];
  const ART_LANGUAGES: SelectOption<SettingsDraft["art_language_filter"]>[] = [
    { value: "en_null", label: "English and undefined only" },
    { value: "all", label: "All languages" },
  ];

  // Its sections stay as the user left them across visits and reloads.
  setSectionView(new SectionView(() => true, "settings"));
  const id = $props.id();
  const queryClient = useQueryClient();

  const settingsQuery = createQuery(() => getSettingsOptions());
  /** Every editable setting, taken once they load; the settings store follows the query. */
  const draft = draftOf(
    () => settingsQuery.data && settingsState.toUpdatePayload(),
    settingsState.toUpdatePayload(),
  );
  let canEdit = $derived(settingsQuery.data !== undefined && !settingsQuery.isError);
  let saving = $state(false);
  const showSaving = delayedFlag(() => saving);
  const feedback = createNotifier();
  const updateSettingsRequest = createMutation(() => updateSettingsMutation());
  const catalogQuery = createQuery(() => getCatalogStatusOptions());
  const saveCatalogEnabledRequest = createMutation(() => setCatalogEnabledMutation());
  /** The OvertureDB switch, which its schedule holds rather than the app settings. */
  const catalogDraft = draftOf(() => catalogQuery.data && { enabled: catalogQuery.data.enabled }, {
    enabled: false,
  });
  let catalogEnabledDirty = $derived(
    catalogDraft.current.enabled !== (catalogQuery.data?.enabled ?? false),
  );

  let appearance = $state<AppearancePreferences>({
    ...loadAppearancePreferences(),
    showBackgroundImage: settingsState.show_background_image,
  });

  /** Turn OvertureDB on or off as chosen; returns why it stayed as it was, if it did. */
  async function saveCatalogEnabled(): Promise<string | null> {
    if (!catalogEnabledDirty) return null;
    const enabled = catalogDraft.current.enabled;
    try {
      const status = await saveCatalogEnabledRequest.mutateAsync({ body: { enabled } });
      queryClient.setQueryData(getCatalogStatusOptions().queryKey, status);
      return null;
    } catch (error) {
      return `OvertureDB could not be turned ${enabled ? "on" : "off"}: ${errorMessage(error, "the request failed")}`;
    }
  }

  async function save() {
    if (saving) return;
    saving = true;
    await feedback.attempt("Failed to save settings", async () => {
      const previous = settingsState.current;
      const fresh = await updateSettingsRequest.mutateAsync({ body: draft.current });
      queryClient.setQueryData(getSettingsOptions().queryKey, fresh);
      const catalogFailure = await saveCatalogEnabled();
      // Refetch in the background: art candidates come from remote sources, and
      // waiting for them made saving slow. Library items carry
      // has_incorrect_aspect_ratio, computed for the tolerance, and their theme
      // completeness, which follows OvertureDB's No theme flag.
      void invalidateTags(
        previous.aspect_ratio_tolerance === draft.current.aspect_ratio_tolerance &&
          previous.overturedb_no_theme === draft.current.overturedb_no_theme
          ? ["art", "collections"]
          : ["art", "library", "collections"],
      );
      saveAppearancePreferences(appearance);
      settingsState.show_background_image = appearance.showBackgroundImage;
      applyAppearancePreferences(appearance);
      if (catalogFailure) {
        feedback.error(`Settings saved, but ${catalogFailure}`);
      } else {
        uiState.closePopup();
        feedback.success("Settings saved.");
      }
    });
    saving = false;
  }

  /** Put every setting back to its default in the form; only Save keeps it. */
  function resetToDefaults() {
    Object.assign(draft.current, DEFAULT_APP_SETTINGS);
    appearance = { ...DEFAULT_APPEARANCE };
  }

  function percent(fraction: number): string {
    return `${Number((fraction * 100).toFixed(1))}%`;
  }
</script>

<PopupShell title="Settings" onclose={() => uiState.closePopup()}>
  <DataStatus label="settings" query={settingsQuery} />
  <fieldset
    disabled={!canEdit || showSaving.current}
    inert={saving}
    aria-label="Application settings"
  >
    <CardColumn>
      <PopupSection label="Workflow">
        <div class="options-col">
          <FieldRow label="Workflow" for="{id}-workflow">
            <Select
              id="{id}-workflow"
              compact
              options={WORKFLOWS}
              bind:value={draft.current.workflow}
            />
          </FieldRow>
          <CheckRow label="Auto-match art on load" bind:checked={draft.current.auto_match_art} />
          <CheckRow
            label="Auto-search themes on load"
            bind:checked={draft.current.auto_search_themes}
          />
          <FieldRow
            label="Auto-advance"
            hint="After a selection, open the next slot, and with Slots and items the next item. The Themes workflow has one slot, so there Slots behaves like Off."
          >
            <SegmentedControl
              label="Auto-advance"
              options={AUTO_ADVANCE}
              bind:value={draft.current.auto_advance}
            />
          </FieldRow>
          <CheckRow
            label="Skip completed slots and items"
            bind:checked={draft.current.auto_advance_skip_completed}
            disabled={draft.current.auto_advance === "off"}
          />
          <FieldRow label="Auto-unmonitor" for="{id}-unmonitor">
            <Select
              id="{id}-unmonitor"
              compact
              options={AUTO_UNMONITOR}
              bind:value={draft.current.auto_unmonitor}
            />
          </FieldRow>
        </div>
      </PopupSection>

      <PopupSection label="Artwork">
        <div class="options-col">
          <FieldRow label="Aspect ratio control" for="{id}-aspect">
            <Select
              id="{id}-aspect"
              compact
              options={ASPECT_TOLERANCE_OPTIONS}
              bind:value={draft.current.aspect_ratio_tolerance}
            />
          </FieldRow>
          <CheckRow
            label="Skip TMDB images from {settingsState.media_server_name}"
            bind:checked={draft.current.skip_media_server_tmdb_urls}
          />
          <CheckRow
            label="Disable fetching art from {settingsState.media_server_name}"
            bind:checked={draft.current.disable_media_server_art}
          />
          <CheckRow
            label="Show art from Mediux"
            hint="Looks up the titles you open on mediux.io by their TMDB ID."
            bind:checked={draft.current.mediux_art}
          />
          {#if settingsState.current.tmdb_configured || draft.current.mediux_art}
            <FieldRow label="TMDB and Mediux image languages" for="{id}-art-lang">
              <Select
                id="{id}-art-lang"
                compact
                options={ART_LANGUAGES}
                bind:value={draft.current.art_language_filter}
              />
            </FieldRow>
          {/if}
        </div>
      </PopupSection>

      <PopupSection label="Themes">
        <div class="options-col">
          <div class="form-row">
            <label for="theme-search-format">Theme search query</label>
            <input
              id="theme-search-format"
              type="text"
              class="text-input"
              aria-describedby="theme-search-variables"
              bind:value={draft.current.theme_search_format}
              placeholder={DEFAULT_APP_SETTINGS.theme_search_format}
            />
          </div>
          <span class="hint" id="theme-search-variables">
            Variables: <code>{"{title}"}</code> <code>{"{year}"}</code>
          </span>
          <div class="duration-range">
            <div class="duration-field">
              <label for="min-theme-duration">Shortest theme (seconds)</label>
              <input
                id="min-theme-duration"
                type="number"
                class="number-input"
                min="0"
                bind:value={draft.current.min_duration_seconds}
              />
            </div>
            <div class="duration-field">
              <label for="max-theme-duration">Longest theme (seconds)</label>
              <input
                id="max-theme-duration"
                type="number"
                class="number-input"
                min="0"
                bind:value={draft.current.max_duration_seconds}
              />
            </div>
          </div>
          <CheckRow
            label="Normalize theme loudness"
            bind:checked={draft.current.normalize_theme_loudness}
          />
        </div>
      </PopupSection>

      <PopupSection label="Collections">
        <GlobalCollectionDefaults {draft} />
      </PopupSection>

      <PopupSection label="OvertureDB">
        <DataStatus label="OvertureDB status" query={catalogQuery} />
        {#if catalogQuery.data}
          <OvertureDbSettings
            {draft}
            bind:enabled={catalogDraft.current.enabled}
            disabled={catalogSyncState.running}
          />
        {/if}
      </PopupSection>

      <PopupSection label="Appearance">
        <div class="options-col">
          <FieldRow label="Theme">
            <SegmentedControl label="Theme" options={THEMES} bind:value={appearance.theme} />
          </FieldRow>
          <CheckRow
            label="Increase contrast"
            bind:checked={
              () => appearance.contrast === "more",
              (more) => (appearance.contrast = more ? "more" : "standard")
            }
          />
          <FieldRow label="Accent color" for="accent-color">
            <ColorInput
              id="accent-color"
              label="Accent color"
              bind:value={appearance.accentColor}
              disabled={!canEdit || showSaving.current}
            />
          </FieldRow>
          <CheckRow label="Show background image" bind:checked={appearance.showBackgroundImage} />
        </div>
      </PopupSection>
    </CardColumn>
  </fieldset>
  {#snippet footer()}
    <button
      type="button"
      class="btn btn-secondary actions-start"
      onclick={resetToDefaults}
      disabled={showSaving.current || !canEdit}>Reset to defaults</button
    >
    <button type="button" class="btn btn-secondary" onclick={() => uiState.closePopup()}
      >Cancel</button
    >
    <button
      type="button"
      class="btn btn-primary"
      onclick={save}
      disabled={showSaving.current || !canEdit}
    >
      {showSaving.current ? "Saving..." : "Save"}
    </button>
  {/snippet}
</PopupShell>

<style>
  .duration-range {
    display: flex;
    flex-flow: row wrap;
    gap: var(--space-2) var(--space-6);
  }
  .duration-field {
    flex: 1 1 16rem;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--space-3);
  }
</style>
