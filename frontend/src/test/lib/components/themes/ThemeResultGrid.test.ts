import { fireEvent, render, screen } from "@testing-library/svelte";
import { expect, it, vi } from "vitest";
import ThemeResultGrid from "../../../../lib/components/themes/ThemeResultGrid.svelte";
import type { ThemeResult } from "../../../../lib/utils/themes/themeSearch";
import { themeSearchResult } from "../../../helpers/fixtures";

const results: ThemeResult[] = [
  {
    ...themeSearchResult({
      id: "abc123_DEF0",
      title: "Main Theme",
      channel: "OST Channel",
      duration: 65,
    }),
    sources: ["current", "overturedb"],
  },
  { ...themeSearchResult({ id: "xyz987_GHI1", title: "Other Theme" }), sources: ["themerrdb"] },
];

it("shows each video with its facts and what names it as the subject's", () => {
  render(ThemeResultGrid, { results, onSelect: vi.fn() });

  expect(screen.getByText("OST Channel")).toBeInTheDocument();
  expect(screen.getByText("1:05")).toBeInTheDocument();
  expect(screen.getByTitle("Main Theme")).toHaveAttribute(
    "src",
    "https://www.youtube-nocookie.com/embed/abc123_DEF0",
  );
  expect(screen.getByText("Currently selected")).toHaveAttribute("data-tone", "success");
  expect(screen.getByText("OvertureDB")).toHaveAttribute("data-tone", "accent");
  expect(screen.getByText("ThemerrDB")).toHaveAttribute("data-tone", "warning");
  expect(screen.getByRole("button", { name: "Overwrite" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Select" })).toBeInTheDocument();
});

it("uses the caller's labels and passes on the video selected", async () => {
  const onSelect = vi.fn();
  render(ThemeResultGrid, {
    results,
    selectLabel: (video: ThemeResult) => (video.sources.includes("current") ? "Assigned" : "Queue"),
    onSelect,
  });

  await fireEvent.click(screen.getByRole("button", { name: "Queue" }));

  expect(screen.getByRole("button", { name: "Assigned" })).toBeInTheDocument();
  expect(onSelect).toHaveBeenCalledExactlyOnceWith(results[1]);
});
