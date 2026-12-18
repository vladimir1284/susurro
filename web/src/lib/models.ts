// The Models screen's logic, apart from the DOM: what a slot is, what is sent
// to save it, what its status reads, and the core.toml that says the same.
//
// The core is the authority on everything here (spec 06): it validates each
// field again, classifies an endpoint as local or remote, and refuses a remote
// one without confirmation. These helpers only keep the console from sending
// what the core would refuse anyway.

export type SlotId = "stt" | "llm" | "assistant";
export type Locality = "local" | "remote";
export type Source = "default" | "toml" | "overlay";

// A slot as the `models` event describes it. An API key never arrives: only
// whether there is one.
export interface SlotInfo {
  backend: string;
  base_url?: string;
  model?: string;
  device?: string;
  compute_type?: string;
  temperature?: number;
  context_tokens?: number;
  api_key_set?: boolean;
  locality: Locality;
  source: Source;
}

export interface ModelsInfo {
  editable: boolean;
  overlay: "none" | "active" | "off";
  contextTokens: number;
  profileBudgetChars: number | null;
  stt: SlotInfo;
  llm: SlotInfo;
  assistant: SlotInfo | null;
}

export interface CheckResult {
  slot: SlotId;
  status: "ok" | "warn" | "fail";
  name: string;
  detail: string;
  locality: Locality;
}

// What the editor holds for one slot. `apiKey`: undefined keeps the key there
// is, "" removes it, text replaces it.
export interface SlotDraft {
  backend: string;
  baseUrl: string;
  model: string;
  device: string;
  computeType: string;
  temperature: number;
  // null: not declared, so the core sets no profile budget.
  contextTokens: number | null;
  apiKey?: string;
}

export const DEFAULT_URL: Record<SlotId, string> = {
  stt: "http://127.0.0.1:8081",
  llm: "http://127.0.0.1:8080",
  assistant: "http://127.0.0.1:8080",
};

// Text shortcuts for the address, not discovery: the console never scans the
// network. The ports are each server's default (llama.cpp: as of build 10240,
// `llama-server --help`; the others from their documentation, 2026-12-17).
export const QUICK_FILL: { label: string; url: string }[] = [
  { label: "llama.cpp :8080", url: "http://127.0.0.1:8080" },
  { label: "Ollama :11434", url: "http://127.0.0.1:11434" },
  { label: "LM Studio :1234", url: "http://127.0.0.1:1234" },
  { label: "vLLM :8000", url: "http://127.0.0.1:8000" },
];

export function draftOf(slot: SlotId, info: SlotInfo | null, from?: SlotInfo | null): SlotDraft {
  const base = info ?? from ?? null;
  return {
    backend: base?.backend ?? (slot === "stt" ? "whispercpp" : "openai"),
    baseUrl: base?.base_url ?? DEFAULT_URL[slot],
    model: base?.model ?? (slot === "stt" ? "" : "local"),
    device: base?.device ?? "auto",
    computeType: base?.compute_type ?? "int8",
    temperature: base?.temperature ?? 0.3,
    // A slot already configured keeps saying what it said: a context it never
    // declared stays undeclared, so saving another slot does not invent one.
    contextTokens: base ? declaredContext(base.context_tokens) : 16384,
    // A questions slot started from the hint model does not carry its key.
    apiKey: info === null && from ? "" : undefined,
  };
}

// A context the core counts: a whole number above zero. Anything else is none.
export function declaredContext(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) && value > 0 ? value : null;
}

// The slot as `models.save` takes it: only the fields its backend accepts.
export function payloadOf(slot: SlotId, draft: SlotDraft): Record<string, unknown> {
  // The context is the hint server's, declared whatever answers: it sizes the profile budget.
  const context = slot === "llm" ? declaredContext(draft.contextTokens) : null;
  if (draft.backend === "fake") return context === null ? { backend: "fake" } : { backend: "fake", context_tokens: context };
  if (slot === "stt") {
    if (draft.backend === "whispercpp") return { backend: "whispercpp", base_url: draft.baseUrl.trim() };
    const out: Record<string, unknown> = { backend: "whisper", model: draft.model.trim() };
    if (draft.device.trim()) out.device = draft.device.trim();
    if (draft.computeType.trim()) out.compute_type = draft.computeType.trim();
    return out;
  }
  const out: Record<string, unknown> = {
    backend: "openai", base_url: draft.baseUrl.trim(), model: draft.model.trim(),
    temperature: draft.temperature,
  };
  if (context !== null) out.context_tokens = context;
  if (draft.apiKey !== undefined) out.api_key = draft.apiKey;
  return out;
}

// The slot that is in effect, sent back unchanged when another one is saved.
export function payloadOfInfo(slot: SlotId, info: SlotInfo): Record<string, unknown> {
  return payloadOf(slot, { ...draftOf(slot, info), apiKey: undefined });
}

// Problems the core would refuse, said before sending. Empty when fine.
export function draftProblems(slot: SlotId, draft: SlotDraft): string[] {
  const out: string[] = [];
  const needsUrl = slot === "stt" ? draft.backend === "whispercpp" : draft.backend === "openai";
  if (needsUrl) {
    const problem = urlProblem(draft.baseUrl);
    if (problem) out.push(problem);
  }
  if (slot !== "stt" && draft.backend === "openai") {
    if (!draft.model.trim()) out.push("Model is empty: write the name the server expects (llama.cpp accepts any).");
    if (!(draft.temperature >= 0 && draft.temperature <= 2)) out.push("Temperature goes from 0 to 2.");
  }
  // Empty is allowed: no context declared, no profile budget.
  const ctx = draft.contextTokens;
  const empty = ctx === null || ctx === undefined || (typeof ctx === "number" && Number.isNaN(ctx));
  if (slot === "llm" && draft.backend === "openai" && !empty && !(Number.isInteger(ctx) && (ctx as number) > 0)) {
    out.push("Context must be a whole number of tokens.");
  }
  return out;
}

export function urlProblem(raw: string): string | null {
  let url: URL;
  try {
    url = new URL(raw.trim());
  } catch {
    return "The address must look like http://host:port.";
  }
  if (url.protocol !== "http:" && url.protocol !== "https:") return "The address must start with http:// or https://.";
  if (url.username || url.password) return "No name or password in the address; use the API key field.";
  if ((url.pathname !== "/" && url.pathname !== "") || url.search || url.hash) {
    return "Only http://host:port: no path (the core adds /v1/… itself).";
  }
  return null;
}

export type SlotStatus = "not-configured" | "ready" | "warning" | "unavailable" | "not-tested";

export const STATUS_TEXT: Record<SlotStatus, string> = {
  "not-configured": "Not configured",
  ready: "Ready",
  warning: "Works, with a warning",
  unavailable: "Unavailable",
  "not-tested": "Not tested yet",
};

export function slotStatus(info: SlotInfo | null, check: CheckResult | undefined): SlotStatus {
  if (info !== null && info.backend === "fake") return "not-configured";
  if (!check) return "not-tested";
  return check.status === "ok" ? "ready" : check.status === "warn" ? "warning" : "unavailable";
}

// A slot's status in context: questions answered by the hint model are as
// ready as the hint model is, whatever the check said about "questions".
export function statusOf(slot: SlotId, models: ModelsInfo | null, checks: CheckResult[] | null): SlotStatus {
  const info = models ? models[slot] : null;
  if (slot === "assistant" && info === null) return statusOf("llm", models, checks);
  return slotStatus(info, checks?.find((r) => r.slot === slot));
}

export function hostOf(info: SlotInfo | null): string {
  if (info === null) return "";
  if (!info.base_url) return info.backend === "whisper" ? "built into Susurro" : "";
  try {
    return new URL(info.base_url).host;
  } catch {
    return info.base_url;
  }
}

// What the backend name means to someone who has never seen the toml.
export function describe(slot: SlotId, info: SlotInfo | null): string {
  if (info === null) return "the hint model";
  if (info.backend === "fake") return slot === "stt" ? "demo: no real transcription" : "demo: canned text";
  if (info.backend === "whisper") return `faster-whisper${info.model ? ` · ${info.model}` : " · by language"}`;
  if (info.backend === "whispercpp") return `whisper.cpp · ${hostOf(info)}`;
  return `${info.model ?? "local"} · ${hostOf(info)}`;
}

// The slots whose server is outside this machine's networks, by host.
export function remoteHosts(models: ModelsInfo | null): string[] {
  if (!models) return [];
  const slots = [models.stt, models.llm, models.assistant].filter((s): s is SlotInfo => s !== null);
  return [...new Set(slots.filter((s) => s.locality === "remote").map(hostOf))];
}

// The same configuration as core.toml text, for anyone who wants it in the
// file. Generated here and never written by the core. A key is never shown.
export function equivalentToml(models: ModelsInfo): string {
  const lines: string[] = [];
  const value = (v: unknown) => (typeof v === "string" ? JSON.stringify(v) : String(v));
  const section = (name: string, info: SlotInfo, keys: (keyof SlotInfo)[]) => {
    lines.push(`[${name}]`);
    for (const key of keys) if (info[key] !== undefined && info[key] !== "") lines.push(`${key} = ${value(info[key])}`);
    if (info.api_key_set) lines.push(`# api_key = "…"  (set; not shown)`);
    lines.push("");
  };
  section("stt", models.stt, ["backend", "base_url", "model", "device", "compute_type"]);
  section("llm", models.llm, ["backend", "base_url", "model", "temperature", "context_tokens"]);
  if (models.assistant) section("assistant", models.assistant, ["backend", "base_url", "model", "temperature"]);
  else lines.push("# no [assistant]: the hint model answers questions too", "");
  return lines.join("\n").trimEnd() + "\n";
}

export function fromEvent(event: {
  editable: boolean; overlay: string; context_tokens: number; profile_budget_chars: number | null;
  stt: SlotInfo; llm: SlotInfo; assistant: SlotInfo | null;
}): ModelsInfo {
  return {
    editable: event.editable,
    overlay: event.overlay as ModelsInfo["overlay"],
    contextTokens: event.context_tokens,
    profileBudgetChars: event.profile_budget_chars,
    stt: event.stt, llm: event.llm, assistant: event.assistant,
  };
}

export const REMOTE_REFUSAL = "needs explicit confirmation";

// What a check result means to a person (spec 06, "Mensajes de error"). The
// core's own detail stays available next to it, verbatim.
export function humanCheck(result: CheckResult, url?: string): string {
  const { status, detail } = result;
  if (status === "ok") return "Answered.";
  if (detail.includes("--reasoning off")) {
    return "This model thinks before it answers, so every hint would come back empty. Turn thinking off in the server (for llama.cpp: --reasoning off).";
  }
  if (detail.includes("answered with no text")) return "The server answered with no text.";
  if (/Is (the model server|whisper-server) running/.test(detail)) {
    return `Nothing answered at ${url ?? "that address"}. Is the server running, and is the address right?`;
  }
  if (detail.startsWith("backend 'fake'")) return "Demo backend: nothing real is behind it.";
  if (detail.includes("not cached")) return "The weights are not downloaded yet: the first Start downloads them, which takes minutes.";
  return detail;
}
