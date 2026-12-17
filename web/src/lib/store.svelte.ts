// The console's state: the protocol state (a pure reducer, see state.ts) plus
// what only the UI knows. One instance, `app`.
//
// Level meters arrive ten times a second. They live apart from the rest of the
// state so that an event of that rate redraws bars and nothing else.

import type { AppEvent, Lane, RecordLevel } from "./protocol";
import { connectLink, type Link } from "./socket";
import { apply, bleedStep, initial, isLive, type State } from "./state";
import type { Level } from "./protocol";

export type Tab = "transcript" | "notes" | "ask";
export type Sheet = "menu" | "audio" | "status" | null;
export type HintStyle = "conversational" | "technical" | "business";
export const HINT_STYLES: readonly HintStyle[] = ["conversational", "technical", "business"];

const params = typeof location === "undefined" ? new URLSearchParams() : new URLSearchParams(location.search);

class App {
  // The protocol state. A new object per event, so no deep proxy is needed.
  s = $state.raw<State>(initial());
  levels = $state.raw<Record<string, Level>>({});

  token = params.get("token") ?? "";
  // `?profile=` preselects; `?mode=` overrides the profile's hint style, only when present.
  presetProfile = params.get("profile") ?? "";
  presetMode = HINT_STYLES.find((style) => style === params.get("mode")) ?? null;

  // UI state.
  profileId = $state(this.presetProfile);
  recordChoice = $state<RecordLevel | null>(null);
  tab = $state<Tab>("transcript");
  sheet = $state<Sheet>(null);
  hintStyle = $state<HintStyle | null>(null);
  pinned = $state(true);
  highlightNoteId = $state<string | null>(null);
  // The mode the session was started with: what automatic hints use.
  sessionMode = $state<string | null>(null);
  // Whether the notes held now were exported from this browser.
  notesExported = $state(false);
  // Seconds on the session clock at the last event that carried one, and when.
  clockAt = $state<{ t: number; at: number } | null>(null);
  // Counters the profile editor watches: a new listing is the acknowledgement
  // of a save, a new error is its refusal, a preamble answers a preview.
  listingSeq = $state(0);
  errorSeq = $state(0);
  previewsPending = $state(0);
  // The Models screen watches these: a new `models` acknowledges a save, and a
  // check is running from this console until its answer arrives.
  modelsSeq = $state(0);
  checking = $state(false);

  private link: Link | null = null;
  private notesBeforeReconnect = new Set<string>();
  // A Start waiting for the core to accept its `session.config`.
  private startPending = false;

  start(): void {
    this.link = connectLink({
      token: this.token,
      onEvent: (event) => this.dispatch(event),
      onOpen: () => {
        // A core that restarted forgot that this console was watching.
        if (this.sheet === "audio" || this.audioScreen) this.send({ type: "devices.open" });
        // For the record selector's default and whether it may be changed.
        this.send({ type: "sessions.request" });
      },
    });
  }

  // Set by the audio screen while it is open (see AudioPanel).
  audioScreen = false;

  send(message: Record<string, unknown>): void {
    this.link?.send(message);
  }

  dispatch(event: AppEvent): void {
    if (event.type === "levels") {
      this.levels = event.levels;
      return;
    }
    const before = this.s;
    this.s = apply(before, event);
    if (event.type === "profiles") this.listingSeq++;
    if (event.type === "error") this.errorSeq++;
    if (event.type === "models") this.modelsSeq++;
    if (event.type === "models.checked" || event.type === "connection") this.checking = false;
    // The core refused this console's check (one is already running) or failed it.
    if (event.type === "error" && this.checking && /check/.test(event.detail)) this.checking = false;
    if (event.type === "preamble") this.previewsPending = Math.max(0, this.previewsPending - 1);
    if (event.type === "transcript.final" || event.type === "transcript.partial" || event.type === "note") {
      this.clockAt = { t: event.t, at: Date.now() };
    }
    if (event.type === "connection") {
      // The reducer drops the session's notes on reconnect and the core sends
      // them again: those are not new, and do not undo an export.
      if (event.connected) this.notesBeforeReconnect = new Set(before.notes.map((n) => n.id));
      this.levels = {};
    }
    if (
      event.type === "note" &&
      this.s.notes.length !== before.notes.length &&
      !this.notesBeforeReconnect.has(event.note_id)
    ) {
      this.notesExported = false;
    }
    if (this.startPending) {
      if (event.type === "state" && event.session === "configured") {
        this.startPending = false;
        this.send({ type: "session.start" });
      } else if (
        event.type === "error" || event.type === "connection" ||
        (event.type === "state" && event.session === "live")
      ) {
        // Refused, the link dropped, or another console already started one.
        // A state still idle may be a lane change broadcast before the config
        // was read, so it does not cancel.
        this.startPending = false;
      }
    }
    if (event.type === "state" && event.session === "live" && !isLive(before)) {
      this.clockAt = null;
      this.pinned = true;
    }
  }

  // -- derived ------------------------------------------------------------- //

  get profile() {
    return this.s.profiles.find((p) => p.id === this.profileId) ?? null;
  }

  // What the Hint button asks for: the chip chosen, else the session's style.
  get hintMode(): HintStyle {
    const mode = this.hintStyle ?? this.sessionMode ?? this.profile?.mode ?? "conversational";
    return (HINT_STYLES as readonly string[]).includes(mode) ? (mode as HintStyle) : "conversational";
  }

  get canAct(): boolean {
    return this.s.connected && isLive(this.s);
  }

  // -- commands -------------------------------------------------------------- //

  startSession(): void {
    const profile = this.profile;
    if (!profile) return;
    // The profile decides the language and the hint style (F1). Sending
    // anything else would let the two disagree, and the core rejects that.
    const mode = this.presetMode || profile.mode;
    const config: Record<string, unknown> = {
      type: "session.config", profile_id: profile.id, language: profile.language, mode,
    };
    if (this.recordChoice !== null && this.s.recordFromConsole) config.record = this.recordChoice;
    this.sessionMode = mode;
    this.hintStyle = null;
    // Start only once the core has accepted the configuration: sent together, a
    // refused config would still be followed by a Start, which goes live with
    // whatever profile was configured before while the screen shows this one.
    this.startPending = true;
    this.send(config);
    this.recordChoice = null;
  }

  stop(): void {
    this.send({ type: "session.stop" });
  }

  hint(): void {
    if (this.canAct) this.send({ type: "hint.request", mode: this.hintMode });
  }

  toggleAutoHints(): void {
    this.send({ type: "hints.auto", enabled: !this.s.hintsAuto });
  }

  addNote(text: string): void {
    this.send({ type: "note.add", text });
  }

  clearNotes(): void {
    this.send({ type: "notes.clear" });
  }

  ask(question: string): void {
    this.send({ type: "ask.request", question });
  }

  cancelAsk(id: string): void {
    this.send({ type: "ask.cancel", ask_id: id });
  }

  bleed(direction: 1 | -1): void {
    this.send({ type: "bleed.set", ratio: bleedStep(this.s.bleedRatio, direction) });
  }

  setRecording(level: RecordLevel): void {
    if (isLive(this.s)) this.send({ type: "recording.set", level });
    else this.recordChoice = level;
  }

  // The level one step down: audio, then transcript, then off.
  lowerRecording(): void {
    const next: Record<RecordLevel, RecordLevel | null> = { audio: "transcript", transcript: "off", off: null };
    const level = next[this.s.recordLevel];
    if (level) this.send({ type: "recording.set", level });
  }

  requestProfile(id: string): void {
    this.send({ type: "profile.request", profile_id: id });
  }

  saveProfile(id: string, draft: { label: string; language: string; mode: string; context: Record<string, string> }): void {
    this.send({ type: "profile.save", profile_id: id, ...draft });
  }

  deleteProfile(id: string): void {
    this.send({ type: "profile.delete", profile_id: id });
  }

  // Ask the core what a draft would prefill, exactly.
  previewProfile(context: Record<string, string>): void {
    this.previewsPending++;
    this.send({ type: "profile.preview", context });
  }

  // -- models ------------------------------------------------------------------ //

  saveModels(slots: { stt: unknown; llm: unknown; assistant: unknown }, confirmRemote = false): void {
    this.send({ type: "models.save", ...slots, confirm_remote: confirmRemote });
  }

  resetModels(): void {
    this.send({ type: "models.reset" });
  }

  // Test the models in effect, or a draft of some slots. Background in the core.
  checkModels(draft: Record<string, unknown> = {}): void {
    if (this.checking) return;
    this.checking = true;
    this.send({ type: "models.check", draft });
  }

  // -- recorded sessions ------------------------------------------------------ //

  requestSessions(): void {
    this.send({ type: "sessions.request" });
  }

  loadSession(id: string): void {
    this.send({ type: "session.load", session_id: id });
  }

  deleteSession(id: string): void {
    this.send({ type: "session.delete", session_id: id });
  }

  // Keeps the transcript. The review is loaded again: its `audio` is gone.
  deleteAudio(id: string): void {
    this.send({ type: "session.delete_audio", session_id: id });
    this.loadSession(id);
  }

  exportSession(id: string): void {
    this.send({ type: "session.export", session_id: id });
  }

  // The export was handed to the user; forget it.
  consumeExport(): void {
    this.s = { ...this.s, export: null };
  }

  // Where the player reads a session's audio. The token goes in the query as
  // everywhere else: an <audio> element cannot send a header.
  audioUrl(id: string): string {
    return `/sessions/${encodeURIComponent(id)}/audio.wav?token=${encodeURIComponent(this.token)}`;
  }

  selectSource(lane: Lane, source: string | null): void {
    this.send({ type: "devices.select", lane, source });
  }

  probeMic(): void {
    this.send({ type: "devices.probe", lane: "mic" });
  }

  // -- sheets ---------------------------------------------------------------- //

  openSheet(sheet: Exclude<Sheet, null>): void {
    if (this.sheet === null) history.pushState({ sheet: true }, "");
    const wasAudio = this.sheet === "audio";
    this.sheet = sheet;
    if (sheet === "audio") this.send({ type: "devices.open" });
    else if (wasAudio) this.send({ type: "devices.close" });
  }

  closeSheet(): void {
    if (this.sheet === null) return;
    // Back button and Escape both end here: pop the entry the sheet pushed.
    if (history.state?.sheet) history.back();
    else this.sheetClosed();
  }

  // The sheet is gone (popstate, or the close above).
  sheetClosed(): void {
    if (this.sheet === "audio") this.send({ type: "devices.close" });
    this.sheet = null;
  }
}

export const app = new App();
