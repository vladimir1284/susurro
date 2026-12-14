import { describe, expect, it } from "vitest";
import {
  estimateTokens, preambleChars, preambleText, problems, sameDraft, sizeLevel, slugify, validId,
} from "./profile-size";

describe("preamble", () => {
  it("builds the text of Profile.preamble(): headings in the contract order", () => {
    // Order is a contract: the core's prefix cache depends on it.
    expect(preambleText({ notes: "n", resume: "r", role: "o" })).toBe(
      "## BACKGROUND\nr\n\n## THIS SESSION\no\n\n## NOTES\nn",
    );
  });

  it("skips empty and blank sections and trims the rest", () => {
    expect(preambleText({ resume: "  a  ", role: "   ", notes: "" })).toBe("## BACKGROUND\na");
    expect(preambleText({})).toBe("");
  });

  it("counts what it builds", () => {
    // "## BACKGROUND\n" is 14, "x" 1, "\n\n" 2, "## NOTES\n" 9, "y" 1.
    expect(preambleChars({ resume: "x", notes: "y" })).toBe(14 + 1 + 2 + 9 + 1);
  });
});

describe("size", () => {
  it("tokens are an estimate: ceil(chars / 4)", () => {
    expect([0, 1, 4, 5, 3120].map(estimateTokens)).toEqual([0, 1, 1, 2, 780]);
  });

  it("the level follows the share of the core's budget", () => {
    expect(sizeLevel(100, 1000)).toBe("neutral");
    expect(sizeLevel(500, 1000)).toBe("warn");
    expect(sizeLevel(999, 1000)).toBe("warn");
    expect(sizeLevel(1000, 1000)).toBe("danger");
  });

  it("without a budget there is nothing to warn about", () => {
    expect(sizeLevel(10_000_000, null)).toBe("neutral");
    expect(sizeLevel(10, 0)).toBe("neutral");
  });
});

describe("ids", () => {
  it("makes a file-safe id from a label, without accents", () => {
    expect(slugify("Reunión de cliente — industrial", [])).toBe("reunion-de-cliente-industrial");
    expect(slugify("  Senior backend / platform  ", [])).toBe("senior-backend-platform");
  });

  it("never returns an empty id", () => {
    expect(slugify("¿¿¿", [])).toBe("profile");
    expect(slugify("", [])).toBe("profile");
  });

  it("adds a suffix when the id is taken", () => {
    expect(slugify("Acme", ["acme"])).toBe("acme-2");
    expect(slugify("Acme", ["acme", "acme-2"])).toBe("acme-3");
  });

  it("generated ids are always valid for the core", () => {
    for (const label of ["../x", "a/b", "..", "ñandú", "日本語"]) expect(validId(slugify(label, []))).toBe(true);
  });

  it("refuses what the core refuses", () => {
    for (const bad of ["", ".", "..", "../x", "a/b", "a\\b"]) expect(validId(bad)).toBe(false);
    expect(validId("ok-1")).toBe(true);
  });
});

describe("validation", () => {
  const ok = { label: "A", language: "en", mode: "technical", context: { resume: "x" } };

  it("accepts a complete draft", () => {
    expect(problems(ok)).toEqual([]);
  });

  it("asks for a label, and for some text in at least one section", () => {
    expect(problems({ ...ok, label: "  " })).toHaveLength(1);
    expect(problems({ ...ok, context: { resume: "   " } })).toHaveLength(1);
    expect(problems({ ...ok, label: "", context: {} })).toHaveLength(2);
  });

  it("detects changes, treating a missing section as empty", () => {
    expect(sameDraft(ok, { ...ok, context: { resume: "x", notes: "" } })).toBe(true);
    expect(sameDraft(ok, { ...ok, mode: "business" })).toBe(false);
    expect(sameDraft(ok, { ...ok, context: { resume: "x!" } })).toBe(false);
  });
});
