import { fireEvent, screen } from "@testing-library/svelte";
import { expect, it } from "vitest";
import CollectionPolicyFields from "../../../../lib/components/collections/CollectionPolicyFields.svelte";
import type { PolicyData } from "../../../../lib/features/collections/collectionFormShared.svelte";
import { chooseOption, renderWithQueryClient } from "../../../helpers/render";

it("overrides each default, and returns to it once cleared", async () => {
  const policy = $state<PolicyData>({});
  renderWithQueryClient(CollectionPolicyFields, {
    policy: { current: policy },
    level: "collection",
    defaults: { home_order: 4, auto_art: ["tmdb"], overturedb_posters: ["individual"] },
    plex: true,
    arr: "Radarr",
    memberLabels: true,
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
  const policy = $state<PolicyData>({ auto_art: ["tmdb"], overturedb_posters: ["matte"] });
  renderWithQueryClient(CollectionPolicyFields, { policy: { current: policy }, level: "global" });
  await fireEvent.click(screen.getByRole("checkbox", { name: "OvertureDB" }));
  await fireEvent.click(screen.getByRole("checkbox", { name: "Individual" }));
  expect(new Set(policy.auto_art)).toEqual(new Set(["tmdb", "overturedb"]));
  expect(new Set(policy.overturedb_posters)).toEqual(new Set(["matte", "individual"]));
});
