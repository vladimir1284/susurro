import { describe, expect, it } from "vitest";
import { hashOf, parseHash } from "./view.svelte";

describe("view hash", () => {
  it("reads known routes and falls back to home", () => {
    expect(parseHash("")).toEqual({ route: "/", args: [] });
    expect(parseHash("#/live")).toEqual({ route: "/live", args: [] });
    expect(parseHash("#/audio").route).toBe("/audio");
    expect(parseHash("#/nowhere")).toEqual({ route: "/", args: [] });
  });

  it("the profiles route takes arguments", () => {
    expect(parseHash("#/profiles")).toEqual({ route: "/profiles", args: [] });
    expect(parseHash("#/profiles/acme-2")).toEqual({ route: "/profiles", args: ["acme-2"] });
    expect(parseHash("#/profiles/new/acme")).toEqual({ route: "/profiles", args: ["new", "acme"] });
  });

  it("other routes ignore trailing segments", () => {
    expect(parseHash("#/live/extra")).toEqual({ route: "/live", args: [] });
  });

  it("round-trips", () => {
    for (const hash of ["#/profiles/new/a%20b", "#/profiles", "#/audio"]) {
      const loc = parseHash(hash);
      expect("#" + hashOf(loc.route, loc.args)).toBe(hash);
    }
    expect(hashOf("/")).toBe("");
  });
});
