import { fireEvent, screen, within } from "@testing-library/svelte";
import { expect, it } from "vitest";
import type { CollectionDefaults } from "../../../../generated/rest/types.gen";
import CollectionPolicyFields from "../../../../lib/components/collections/CollectionPolicyFields.svelte";
import { chooseOption, renderWithQueryClient } from "../../../helpers/render";

it("overrides each default, and returns to it once cleared", async () => {
  const policy = $state<Partial<CollectionDefaults>>({});
  renderWithQueryClient(CollectionPolicyFields, {
    policy: { current: policy },
    level: "collection",
    defaults: { home_order: 4, auto_art: ["tmdb"], overturedb_posters: ["individual"] },
    plex: true,
    arr: "Radarr",
  });
  for (const [label, option] of [
    ["Generated colours", "Light"],
    ["Generated poster group", "Hide"],
    ["Background", "Not needed"],
    ["Theme", "Wanted"],
    ["Automatic theme", "Off"],
    ["Request missing", "On"],
  ] as const) {
    await chooseOption(screen.getByLabelText(label), option);
  }
  expect(screen.getByLabelText("Home order")).toHaveAttribute("placeholder", "Default (4)");
  for (const [label, value] of [
    ["Member label", "{group}"],
    ["Radarr tag", "kept"],
    ["Home order", "2"],
  ] as const) {
    await fireEvent.input(screen.getByLabelText(label), { target: { value } });
  }
  expect($state.snapshot(policy)).toEqual({
    generated_style: "light",
    generated_title_only: true,
    backgrounds: false,
    themes: true,
    auto_match_theme: false,
    request_missing: true,
    member_label: "{group}",
    arr_tag: "kept",
    home_order: 2,
  });

  for (const label of ["Member label", "Radarr tag", "Home order"]) {
    await fireEvent.input(screen.getByLabelText(label), { target: { value: "" } });
  }
  expect(policy).toMatchObject({ member_label: null, arr_tag: null, home_order: null });
});

it("orders where automatic art and posters come from", async () => {
  const policy = $state<Partial<CollectionDefaults>>({
    auto_art: ["tmdb"],
    overturedb_posters: ["matte"],
  });
  renderWithQueryClient(CollectionPolicyFields, { policy: { current: policy }, level: "global" });
  await fireEvent.click(screen.getByRole("checkbox", { name: "OvertureDB" }));
  await fireEvent.click(screen.getByRole("checkbox", { name: "Individual" }));
  expect(new Set(policy.auto_art)).toEqual(new Set(["tmdb", "overturedb"]));
  expect(new Set(policy.overturedb_posters)).toEqual(new Set(["matte", "individual"]));
});

it("names inherited values and keeps member effects off the global level", async () => {
  const collectionPolicy = $state<Partial<CollectionDefaults>>({ sync_mode: null });
  const collection = renderWithQueryClient(CollectionPolicyFields, {
    policy: { current: collectionPolicy },
    level: "collection",
    defaults: { sync_mode: "append" },
    arr: "Radarr",
    plex: true,
  });
  expect(screen.getByLabelText("Sync mode")).toHaveTextContent("Default (Append)");
  expect(screen.getByLabelText("Member label")).toBeInTheDocument();
  expect(screen.getByLabelText("Radarr tag")).toBeInTheDocument();
  collection.unmount();

  const globalPolicy = $state<Partial<CollectionDefaults>>({ sync_mode: "sync" });
  renderWithQueryClient(CollectionPolicyFields, {
    policy: { current: globalPolicy },
    level: "global",
    arr: "Radarr",
    plex: true,
  });
  await fireEvent.click(screen.getByLabelText("Sync mode"));
  expect(screen.queryByRole("option", { name: /^Default/ })).toBeNull();
  expect(screen.queryByLabelText("Member label")).toBeNull();
  expect(screen.queryByLabelText("Radarr tag")).toBeNull();
  expect(screen.getByLabelText("Request missing")).toBeInTheDocument();
});

it("keeps Automatic theme in view but off while themes are not needed", () => {
  const policy = $state<Partial<CollectionDefaults>>({ themes: null, auto_match_theme: true });
  renderWithQueryClient(CollectionPolicyFields, {
    policy: { current: policy },
    level: "collection",
    defaults: { themes: false },
  });
  expect(screen.getByLabelText("Automatic theme")).toBeDisabled();
});

it("offers the sorts the server supports", async () => {
  const policy = $state<Partial<CollectionDefaults>>({ order_type: null });
  renderWithQueryClient(CollectionPolicyFields, {
    policy: { current: policy },
    level: "collection",
    orders: ["custom", "critic_rating.desc"],
  });
  await fireEvent.click(screen.getByLabelText("Sort"));
  expect(
    within(screen.getByRole("listbox"))
      .getAllByRole("option")
      .map((option) => option.textContent),
  ).toEqual(["Default", "Custom (manual or source order)", "Critic rating (highest first)"]);
});
