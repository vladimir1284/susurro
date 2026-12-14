// How long a profile is, what it becomes, and whether it can be saved.
//
// The text a profile prefills into the model is built by the core
// (`Profile.preamble()`); `preambleText` is the same rule on the client so the
// size can be shown as someone types. The editor's preview asks the core for
// the real thing (`profile.preview`), and a test compares the two.

export const SECTIONS = [
  { key: "resume", heading: "BACKGROUND", label: "Background",
    help: "Who you are: CV, experience, technologies." },
  { key: "role", heading: "THIS SESSION", label: "This session",
    help: "What this meeting or interview is about: role, agenda, who is on the call." },
  { key: "notes", heading: "NOTES", label: "Standing notes",
    help: "Instructions and facts the model should always have in mind: tone, things to avoid." },
] as const;

export type SectionKey = (typeof SECTIONS)[number]["key"];
export type Context = Partial<Record<SectionKey, string>>;

// An estimate: four characters to a token is a rule of thumb, not a measurement.
// Calibrate with the tokenizer used in bench/ask_eval.py before relying on it.
export const CHARS_PER_TOKEN = 4;

// Where the size meter changes tone, as a share of the budget the core reports.
// Initial values, not measured; kept here so they can be tuned in one place.
export const WARN_AT = 0.5;
export const DANGER_AT = 1;

// Same rule as Profile.preamble(): each non-empty section as "## HEADING\nbody"
// (body trimmed), joined by a blank line. Python's str.strip and JS trim differ
// only on a few exotic whitespace characters.
export function preambleText(context: Context): string {
  const parts: string[] = [];
  for (const { key, heading } of SECTIONS) {
    const body = (context[key] ?? "").trim();
    if (body) parts.push(`## ${heading}\n${body}`);
  }
  return parts.join("\n\n");
}

export function preambleChars(context: Context): number {
  return preambleText(context).length;
}

export function estimateTokens(chars: number): number {
  return Math.ceil(chars / CHARS_PER_TOKEN);
}

export type SizeLevel = "neutral" | "warn" | "danger";

export function sizeLevel(chars: number, budget: number | null): SizeLevel {
  if (budget === null || budget <= 0) return "neutral";
  const share = chars / budget;
  if (share >= DANGER_AT) return "danger";
  if (share >= WARN_AT) return "warn";
  return "neutral";
}

// File-name safe id from a label: lowercase, a-z 0-9 and dashes, no accents.
// A `-2`, `-3`… suffix if taken. Never empty.
export function slugify(label: string, taken: readonly string[]): string {
  const base =
    label
      .normalize("NFD")
      .replace(/[̀-ͯ]/g, "")
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, "-")
      .replace(/^-+|-+$/g, "")
      .slice(0, 60)
      .replace(/-+$/g, "") || "profile";
  if (!taken.includes(base)) return base;
  for (let n = 2; ; n++) {
    const candidate = `${base}-${n}`;
    if (!taken.includes(candidate)) return candidate;
  }
}

// What the core rejects (`_check_id`): path separators, dots, empty.
export function validId(id: string): boolean {
  return id !== "" && id !== "." && id !== ".." && !/[/\\]/.test(id);
}

export interface Draft {
  label: string;
  language: string;
  mode: string;
  context: Context;
}

// Reasons a draft cannot be saved, in the words the form shows. Empty = valid.
export function problems(draft: Draft): string[] {
  const out: string[] = [];
  if (!draft.label.trim()) out.push("Give the profile a label.");
  if (!["en", "es"].includes(draft.language)) out.push("Choose a language.");
  if (!["conversational", "technical", "business"].includes(draft.mode)) out.push("Choose a hint style.");
  if (SECTIONS.every(({ key }) => !(draft.context[key] ?? "").trim())) {
    out.push("Write something in at least one section.");
  }
  return out;
}

export function sameDraft(a: Draft, b: Draft): boolean {
  return (
    a.label === b.label && a.language === b.language && a.mode === b.mode &&
    SECTIONS.every(({ key }) => (a.context[key] ?? "") === (b.context[key] ?? ""))
  );
}
