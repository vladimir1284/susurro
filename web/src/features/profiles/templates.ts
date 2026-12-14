// Starting points for a new profile: structure and prompts, never content. The
// text shown is a `placeholder` (not a value), so nothing here can reach the
// model unless the person writes it. The test fixtures are synthetic and are
// not used as templates.

import type { SectionKey } from "../../lib/profile-size";

export interface Template {
  id: string;
  name: string;
  mode: "conversational" | "technical" | "business";
  labelHint: string;
  placeholders: Record<SectionKey, string>;
}

export const BLANK: Template = {
  id: "blank",
  name: "Blank",
  mode: "conversational",
  labelHint: "A name for this profile",
  placeholders: {
    resume: "Who you are: experience, background, anything the model should know about you.",
    role: "What this session is about and who is in it.",
    notes: "Instructions that always apply: tone, things to avoid.",
  },
};

export const TEMPLATES: readonly Template[] = [
  BLANK,
  {
    id: "technical-interview",
    name: "Technical interview",
    mode: "technical",
    labelHint: "e.g. Backend engineer, technical screen at <company>",
    placeholders: {
      resume: "Your CV in your own words: roles, years, the stack you have really used, two or three stories worth retelling.",
      role: "The position, the company, the interviewers if you know them, the format (live coding, system design, behavioural).",
      notes: "How you want hints: short, with the approach first; what to avoid (inventing experience you do not have).",
    },
  },
  {
    id: "business-meeting",
    name: "Business meeting",
    mode: "business",
    labelHint: "e.g. Call with <client>, partnership",
    placeholders: {
      resume: "Who you represent and what it offers: products, services, what you can really deliver.",
      role: "Who you are meeting, what they care about, what you want out of the meeting. Do not paste a full agenda: hints repeat it.",
      notes: "Terms and names to spell right, things not to promise, the tone you want.",
    },
  },
  {
    id: "casual",
    name: "Casual conversation",
    mode: "conversational",
    labelHint: "e.g. Catch-up with <name>",
    placeholders: {
      resume: "A few lines about you, if it helps the hints sound like you.",
      role: "Who you are talking to and what the conversation is for.",
      notes: "Anything to keep in mind: topics to steer toward or away from.",
    },
  },
];
