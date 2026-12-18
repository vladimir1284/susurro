// Events the core sends to the console (the `type` field discriminates).
//
// Written by reading `core/protocol.py` and `core/server.py`, not generated: a
// field the core adds is not here until someone adds it. Only fields the
// console reads are typed; the rest are ignored on purpose.

import type { CheckResult, SlotInfo } from "./models";
import type { Recording } from "./review";

export type Lane = "mic" | "far";
export type Session = "idle" | "configured" | "live" | (string & {});
export type RecordLevel = "off" | "transcript" | "audio";
export type HintMode = string;

export interface ProfileEntry {
  id: string;
  label: string;
  language: string;
  mode: string;
  // Length of the profile's preamble, as the core measures it.
  chars?: number;
}

// A profile in full, as the editor gets it.
export interface ProfileFull {
  id: string;
  label: string;
  language: string;
  mode: string;
  context: Partial<Record<"resume" | "role" | "notes", string>>;
}

export interface SessionEntry {
  session_id: string;
  profile_id: string;
  started_at: string;
  ended_at: string | null;
  lines: number;
  hints: number;
  questions: number;
  user_notes: number;
  duration_s: number;
  audio_bytes: number;
}

export interface DeviceSource {
  name: string;
  label: string;
  kind: "input" | "monitor";
  default: boolean;
  apps: string[];
}

export interface DeviceLane {
  selected: string | null;
  source: string | null;
  status: string;
}

export interface Probe {
  state: "listening" | "heard" | "silent";
  seconds?: number;
  source?: string;
}

export interface Level {
  peak: number;
  rms: number;
  fault: string | null;
}

export type ServerEvent =
  | { type: "state"; session: Session; stt: string; llm: string;
      lanes: Record<Lane, string>; bleed_ratio?: number; hints_auto?: boolean;
      recording?: RecordLevel }
  | { type: "profiles"; profiles: ProfileEntry[]; budget_chars?: number }
  | { type: "profile"; profile: ProfileFull }
  | { type: "preamble"; chars: number; text: string }
  | { type: "sessions"; recording: boolean; sessions: SessionEntry[];
      record?: { default?: RecordLevel; from_console?: boolean };
      disk?: { used_bytes: number; free_bytes: number } }
  | { type: "session"; session: Recording }
  | { type: "export"; session_id: string; markdown: string }
  | { type: "transcript.partial"; lane: Lane; text: string; t: number }
  | { type: "transcript.final"; lane: Lane; text: string; t: number;
      dur?: number; seq: number }
  | { type: "hint.start"; hint_id: string; trigger: string; mode: HintMode }
  | { type: "hint.delta"; hint_id: string; text: string }
  | { type: "hint.end"; hint_id: string; reason: string; tokens?: number;
      ttft_ms?: number | null }
  | { type: "ask.start"; ask_id: string; question: string }
  | { type: "ask.delta"; ask_id: string; text: string }
  | { type: "ask.end"; ask_id: string; reason: string; ttft_ms?: number | null }
  | { type: "note"; note_id: string; text: string; t: number }
  // The whole list of notes the core still holds: sent to a console that
  // connects with no session live, and emptied after `notes.clear`.
  | { type: "notes"; notes: { note_id: string; text: string; t: number }[] }
  | { type: "devices"; sources: DeviceSource[];
      lanes: Partial<Record<Lane, DeviceLane>>;
      recommended: Partial<Record<Lane, { source: string; reason: string }>>;
      probe?: Probe | null }
  | { type: "levels"; levels: Record<string, Level> }
  | { type: "context"; notes: number; literal_lines: number;
      compacting: boolean; omitted: boolean }
  | { type: "models"; editable: boolean; overlay: string; context_tokens: number;
      profile_budget_chars: number | null; stt: SlotInfo; llm: SlotInfo; assistant: SlotInfo | null }
  | { type: "models.checked"; results: CheckResult[] }
  | { type: "error"; code: string; detail: string };

// What the socket layer feeds the reducer on top of server events.
export type ConnectionEvent = { type: "connection"; connected: boolean; refused?: boolean };

export type AppEvent = ServerEvent | ConnectionEvent;
