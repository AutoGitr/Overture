import { describe, expect, it } from "vitest";
import {
  artTypeSummary,
  collectionSummary,
  moveOrderedSource,
  orderedSources,
  sourceSummary,
  workflowStatusLabel,
  workflowSummary,
} from "../../../../lib/features/operations/assetsPopup";

describe("source order helpers", () => {
  const defaults = ["local_art_matching", "overturedb"] as const;

  it("keeps the chosen sources in their order", () => {
    expect(orderedSources(["overturedb", "local_art_matching"], defaults)).toEqual([
      "overturedb",
      "local_art_matching",
    ]);
  });

  it("puts Current selection at its default place in an order stored without it", () => {
    expect(
      orderedSources(
        ["overturedb", "local_art_matching"],
        ["current_selection", "local_art_matching", "overturedb"],
      ),
    ).toEqual(["current_selection", "overturedb", "local_art_matching"]);
  });

  it("moves a source next to a target without mutating the input", () => {
    const order = ["local_art_matching", "overturedb"];
    expect(moveOrderedSource(order, "overturedb", "local_art_matching")).toEqual([
      "overturedb",
      "local_art_matching",
    ]);
    expect(order).toEqual(["local_art_matching", "overturedb"]);
    expect(moveOrderedSource(order, "overturedb", "overturedb")).toBe(order);
  });
});

describe("workflowStatusLabel", () => {
  it("prioritises downloading, running, then finished", () => {
    const job = { status: "idle" as const, downloading: false, running: false, finished_at: null };
    expect(workflowStatusLabel({ ...job, downloading: true, running: true })).toBe("Downloading");
    expect(workflowStatusLabel({ ...job, status: "stopped" })).toBe("Stopped");
    expect(workflowStatusLabel({ ...job, status: "failed" })).toBe("Failed");
    expect(workflowStatusLabel({ ...job, running: true })).toBe("Running");
    expect(workflowStatusLabel({ ...job, finished_at: "2026-01-01T00:00:00Z" })).toBe("Finished");
    expect(workflowStatusLabel(job)).toBe("Results");
  });
});

describe("summary formatters", () => {
  it("summarises libraries, sources, art types, and workflows", () => {
    expect(collectionSummary(true, null)).toBe("All collections");
    expect(collectionSummary(false, ["Sagas", "Decades"])).toBe("Groups: Sagas, Decades");
    expect(collectionSummary(false, [])).toBe("None");
    expect(collectionSummary(false, ["Sagas"], ["Alien"])).toBe(
      "Groups: Sagas; Collections: Alien",
    );
    expect(sourceSummary(["overturedb"], { overturedb: "OvertureDB" })).toBe("OvertureDB");
    expect(artTypeSummary(["poster", "season_poster"])).toBe("Poster, Season poster");
    expect(workflowSummary({ art: {}, themes: null })).toBe("Art");
    expect(workflowSummary({ art: {}, themes: {} })).toBe("Art + Themes");
  });
});

it("moves a source last when its target is not listed", () => {
  expect(moveOrderedSource(["a", "b"], "a", "gone")).toEqual(["b", "a"]);
});

it("names a source it has no label for by its ID, and only the workflows that run", () => {
  expect(sourceSummary(["tmdb", "new"], { tmdb: "TMDB" })).toBe("TMDB, new");
  expect(workflowSummary({ library_ids: [], art: null, themes: { source_order: [] } })).toBe(
    "Themes",
  );
});
