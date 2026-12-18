import { describe, expect, it } from "vitest";
import {
  draftOf, draftProblems, equivalentToml, humanCheck, payloadOf, payloadOfInfo, remoteHosts, slotStatus, statusOf,
  urlProblem, type ModelsInfo, type SlotInfo,
} from "./models";

const LLM: SlotInfo = {
  backend: "openai", base_url: "http://127.0.0.1:8080", model: "local", temperature: 0.3,
  context_tokens: 16384, api_key_set: true, locality: "local", source: "toml",
};
const STT: SlotInfo = { backend: "whispercpp", base_url: "http://127.0.0.1:8081", locality: "local", source: "toml" };
const MODELS: ModelsInfo = {
  editable: true, overlay: "none", contextTokens: 16384, profileBudgetChars: 1000,
  stt: STT, llm: LLM, assistant: null,
};

describe("what is sent", () => {
  it("carries only the fields each backend takes", () => {
    expect(payloadOfInfo("stt", STT)).toEqual({ backend: "whispercpp", base_url: "http://127.0.0.1:8081" });
    expect(payloadOf("llm", { ...draftOf("llm", LLM), backend: "fake" })).toEqual({ backend: "fake", context_tokens: 16384 });
    expect(payloadOf("assistant", { ...draftOf("assistant", LLM), backend: "fake" })).toEqual({ backend: "fake" });
    const whisper = payloadOf("stt", { ...draftOf("stt", STT), backend: "whisper", model: "" });
    expect(whisper).toEqual({ backend: "whisper", model: "", device: "auto", compute_type: "int8" });
  });

  it("keeps a key it never saw, and only the hint model sends a context", () => {
    const llm = payloadOfInfo("llm", LLM);
    expect(llm).not.toHaveProperty("api_key");
    expect(llm.context_tokens).toBe(16384);
    expect(payloadOf("assistant", draftOf("assistant", LLM))).not.toHaveProperty("context_tokens");
  });

  it("a context core.toml never declared stays undeclared when another slot is saved", () => {
    const { context_tokens: _, ...bare } = LLM;
    expect(draftOf("llm", bare).contextTokens).toBeNull();
    expect(payloadOfInfo("llm", bare)).not.toHaveProperty("context_tokens");
    expect(payloadOfInfo("llm", { ...bare, backend: "fake" })).toEqual({ backend: "fake" });
    expect(draftProblems("llm", draftOf("llm", bare))).toEqual([]);
  });

  it("an emptied context field sends no context, a bad one is refused", () => {
    expect(payloadOf("llm", { ...draftOf("llm", LLM), contextTokens: null })).not.toHaveProperty("context_tokens");
    expect(payloadOf("llm", { ...draftOf("llm", LLM), contextTokens: NaN })).not.toHaveProperty("context_tokens");
    expect(draftProblems("llm", { ...draftOf("llm", LLM), contextTokens: 0 })).toContain("Context must be a whole number of tokens.");
  });

  it("does not hand the hint model's key to a questions model started from it", () => {
    const draft = draftOf("assistant", null, LLM);
    expect(payloadOf("assistant", draft).api_key).toBe("");
  });
});

describe("problems said before sending", () => {
  it.each([
    ["http://127.0.0.1:8080", null],
    ["https://box.lan", null],
    ["127.0.0.1:8080", "http"],
    ["http://h:1/v1", "no path"],
    ["http://u:p@h:1", "password"],
    ["ftp://h", "http"],
  ])("%s", (url, expected) => {
    const problem = urlProblem(url);
    if (expected === null) expect(problem).toBeNull();
    else expect(problem).toMatch(new RegExp(expected));
  });

  it("an empty model name and a context that is not a whole number", () => {
    const issues = draftProblems("llm", { ...draftOf("llm", LLM), model: " ", contextTokens: 1.5 });
    expect(issues).toHaveLength(2);
  });
});

describe("status", () => {
  it("reads each case", () => {
    expect(slotStatus({ ...LLM, backend: "fake" }, undefined)).toBe("not-configured");
    expect(slotStatus(LLM, undefined)).toBe("not-tested");
    const result = { slot: "llm" as const, name: "hints", detail: "", locality: "local" as const };
    expect(slotStatus(LLM, { ...result, status: "ok" })).toBe("ready");
    expect(slotStatus(LLM, { ...result, status: "warn" })).toBe("warning");
    expect(slotStatus(LLM, { ...result, status: "fail" })).toBe("unavailable");
  });

  it("questions answered by the hint model follow it", () => {
    const fake = { ...MODELS, llm: { ...LLM, backend: "fake" } };
    expect(statusOf("assistant", fake, null)).toBe("not-configured");
    const ok = [{ slot: "llm" as const, status: "ok" as const, name: "hints", detail: "", locality: "local" as const }];
    expect(statusOf("assistant", MODELS, ok)).toBe("ready");
  });

  it("names remote hosts once", () => {
    expect(remoteHosts(MODELS)).toEqual([]);
    const remote = { ...LLM, base_url: "http://8.8.8.8:8080", locality: "remote" as const };
    expect(remoteHosts({ ...MODELS, llm: remote, assistant: remote })).toEqual(["8.8.8.8:8080"]);
  });
});

describe("the equivalent core.toml", () => {
  it("says the same without the key", () => {
    const toml = equivalentToml(MODELS);
    expect(toml).toContain('[llm]\nbackend = "openai"\nbase_url = "http://127.0.0.1:8080"');
    expect(toml).toContain("context_tokens = 16384");
    expect(toml).toContain("(set; not shown)");
    expect(toml).toContain("no [assistant]");
    expect(toml).not.toContain("locality");
  });
});

describe("check results, for a person", () => {
  const r = (status: "ok" | "warn" | "fail", detail: string) =>
    ({ slot: "llm" as const, status, name: "hints", detail, locality: "local" as const });
  it("explains the failures seen on real machines", () => {
    expect(humanCheck(r("fail", "http://h ( m ) spends its tokens thinking … `--reasoning off` (or …)"))).toMatch(/thinks before it answers/);
    expect(humanCheck(r("fail", "http://h:1: [Errno 111] Connection refused. Is the model server running, and the tunnel to it open?"), "http://h:1"))
      .toBe("Nothing answered at http://h:1. Is the server running, and is the address right?");
    expect(humanCheck(r("fail", "http://h (m) answered with no text"))).toBe("The server answered with no text.");
    expect(humanCheck(r("warn", "something new"))).toBe("something new");
  });
});
