import { describe, expect, it } from "vitest";
import { parseHash } from "./view.svelte";

describe("view hash", () => {
  it("reads known routes and falls back to home", () => {
    expect(parseHash("")).toBe("/");
    expect(parseHash("#/live")).toBe("/live");
    expect(parseHash("#/audio")).toBe("/audio");
    expect(parseHash("#/nowhere")).toBe("/");
  });
});
